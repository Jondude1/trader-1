"""Hermes, the house AI on Athena, as the paper account's trader.

Hermes is an OpenAI-compatible chat API. Its address, model and key live in
a JSON config file on Nexus (``hermes_config.json`` beside the Atlas hub);
the key is read from that file at call time and never stored in this repo.

:meth:`HermesClient.decide` hands Hermes the account and the live market and
asks for one session's decisions as a single JSON object. The reply is
validated strictly: anything that is not exactly that object raises
:class:`HermesError`, and the session runner turns that into a quiet
no-trade session rather than an error Jon has to look at.
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = "~/Projects/Anzu-1/obelisk/hermes_config.json"

SYSTEM_PROMPT = """You are Hermes, an active day trader managing a PAPER account \
with fake money for Jon. No real money, broker or order exists; every fill \
is simulated at live prices.

Your job is to trade TODAY's market. Sessions run every 30 minutes while \
the market is open, so you will see this account again soon. Each session:
- Scan the whole watchlist for today's strongest opportunity: momentum, the \
size of the day's move ("change_pct"), and where the price sits in its day \
range ("range_pos": 0 is the day's low, 1 is the day's high).
- Buy what is moving. Prefer the strongest name over spreading the account thin.
- Actively manage every open position: hold it, add to it, trim it, or exit \
it entirely — including a position opened earlier today. A position whose \
move is over should be sold, not nursed.
- Judge SPY like any other ticker. Parking the account in an index fund by \
default is not the job.
- Doing nothing is acceptable only when nothing in the watchlist looks worth \
trading today. If you sit out, the note must say so and name what you looked at.

In the data you are given, percentages are fractions: 0.05 means +5%, \
-0.02 means -2%. A field that is null was not available.

Reply with ONLY a JSON object, no prose, no code fence, in exactly this shape:
{"note": "one or two sentences on what you saw today — name the strongest mover", "decisions": [
{"action": "buy" or "sell" or "hold", "ticker": "SPY", "amount_usd": 50, "reason": "one sentence"},
{"action": "sell", "ticker": "TSLA", "shares": 2 or "all", "reason": "one plain sentence"}]}

Rules for decisions:
- "amount_usd" is required on buys and only on buys; never more than the cash shown.
- "shares" is required on sells and only on sells; a number, or "all".
- Tickers must come from the watchlist or the current positions.
- At most 5 trades will be executed; holds do not count.
- Every decision needs a one-sentence "reason" in plain words."""


class HermesError(Exception):
    """Hermes could not be reached, or its reply was not usable."""


#: An injected chat for tests: takes (messages, timeout), returns reply text.
ChatFn = Callable[[list[dict[str, str]], float], str]


def parse_reply(text: str) -> dict[str, Any]:
    """Parse and strictly validate one Hermes reply.

    Tolerates a ```json fence and stray prose around the object. Anything
    else — no object, wrong types, an unknown action, a buy without an
    amount — is a whole-response failure and raises :class:`HermesError`.
    """
    if not isinstance(text, str) or not text.strip():
        raise HermesError("Hermes replied with nothing")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise HermesError("Hermes did not reply with a JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise HermesError(f"Hermes's reply was not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise HermesError("Hermes's reply was not a JSON object")
    note = data.get("note")
    if not isinstance(note, str):
        raise HermesError("Hermes's reply has no session note")
    raw = data.get("decisions")
    if not isinstance(raw, list):
        raise HermesError("Hermes's reply has no decisions list")
    return {"note": note, "decisions": [_validate_decision(d) for d in raw]}


def _validate_decision(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise HermesError("a decision was not an object")
    action = item.get("action")
    if action not in ("buy", "sell", "hold"):
        raise HermesError(f"a decision has an unknown action {action!r}")
    ticker = item.get("ticker")
    if not isinstance(ticker, str) or not ticker.strip():
        raise HermesError("a decision has no ticker")
    reason = item.get("reason", "")
    if not isinstance(reason, str):
        raise HermesError("a decision's reason was not text")
    out: dict[str, Any] = {"action": action, "ticker": ticker.strip().upper(), "reason": reason}
    if action == "buy":
        amount = item.get("amount_usd")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise HermesError("a buy decision has no amount_usd")
        if not math.isfinite(float(amount)):
            raise HermesError("a buy decision's amount_usd was not finite")
        out["amount_usd"] = float(amount)
    if action == "sell":
        shares = item.get("shares")
        if shares != "all":
            if isinstance(shares, bool) or not isinstance(shares, (int, float)):
                raise HermesError("a sell decision's shares must be a number or 'all'")
            if not math.isfinite(float(shares)):
                raise HermesError("a sell decision's shares were not finite")
            shares = float(shares)
        out["shares"] = shares
    return out


class HermesClient:
    """Talks to Hermes using the config file; ``chat`` may be injected for tests."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        *,
        chat: ChatFn | None = None,
    ) -> None:
        if config_path is None:
            config_path = os.environ.get("TRADER_HERMES_CONFIG", DEFAULT_CONFIG)
        self.config_path = Path(config_path).expanduser()
        self._chat_fn = chat
        self._config: dict[str, str] | None = None

    def _load_config(self) -> dict[str, str]:
        if self._config is None:
            try:
                data = json.loads(self.config_path.read_text())
                self._config = {
                    "url": str(data["url"]).rstrip("/"),
                    "model": str(data["model"]),
                    "key": str(data["key"]),
                }
            except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
                raise HermesError(f"Hermes's config could not be read ({exc})") from exc
        return self._config

    def chat(self, messages: list[dict[str, str]], timeout: float = 120) -> str:
        """One chat round-trip; returns the reply text."""
        if self._chat_fn is not None:
            try:
                return self._chat_fn(messages, timeout)
            except HermesError:
                raise
            except Exception as exc:
                raise HermesError(f"Hermes could not be reached ({exc})") from exc
        config = self._load_config()
        body = json.dumps({"model": config["model"], "messages": messages}).encode()
        request = urllib.request.Request(
            f"{config['url']}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {config['key']}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                payload = json.loads(resp.read())
            content = payload["choices"][0]["message"]["content"]
        except (
            urllib.error.URLError,
            OSError,
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
        ) as exc:
            raise HermesError(f"Hermes could not be reached ({exc})") from exc
        if not isinstance(content, str):
            raise HermesError("Hermes's reply had no text")
        return content

    def decide(self, context: Mapping[str, Any], timeout: float = 120) -> dict[str, Any]:
        """Ask Hermes for one session's decisions on this account and market."""
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(context, allow_nan=False)},
        ]
        return parse_reply(self.chat(messages, timeout=timeout))
