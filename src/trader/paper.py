"""The paper-trading account Hermes manages for Jon.

This is a test account with fake money. Jon adds $50 or $100 at a time from
the phone app, and Hermes (the house AI on Athena) day-trades it at live
prices — a session every half hour while the market is open, and whenever
Jon taps "act now". There is no broker anywhere in this module and no real order can ever
be placed: a "trade" is just an entry in a JSON file, filled at the current
quote.

State lives in one JSON file so two processes can share it: the API server
(``trader serve``) and the session loop (``trader paper loop``). Every read
and write happens under an flock on a sibling lock file, and writes are
atomic (temp file + rename), so the two never interleave or tear the file.
"""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trader.service import RequestError

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix fallback, Nexus is Linux
    fcntl = None  # type: ignore[assignment]

ET = ZoneInfo("America/New_York")

#: The tickers Hermes may trade. It can also sell anything the account holds.
WATCHLIST: list[str] = [
    "SPY",
    "QQQ",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "COST",
]

#: The only deposits the app offers: fake money, $50 or $100 at a time.
DEPOSIT_AMOUNTS = (50.0, 100.0)

_FALLBACK_LOCK = threading.Lock()


def now_et() -> datetime:
    return datetime.now(ET)


def default_state_path() -> Path:
    return Path(os.environ.get("TRADER_PAPER_STATE", "paper/state.json"))


def _seed() -> dict[str, Any]:
    return {
        "cash": 0.0,
        "deposits_total": 0.0,
        "positions": {},
        "trades": [],
        "last_session": None,
    }


def _round_shares(value: float) -> float:
    return round(value, 4)


class PaperAccount:
    """One paper account in one JSON file, safe across processes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_state_path()

    # -- file handling ----------------------------------------------------

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is None:  # pragma: no cover - non-Unix fallback
            with _FALLBACK_LOCK:
                yield
            return
        fd = os.open(self.path.with_suffix(self.path.suffix + ".lock"), os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _load(self) -> dict[str, Any]:
        try:
            state = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return _seed()
        if not isinstance(state, dict) or "cash" not in state:
            return _seed()
        seed = _seed()
        seed.update(state)
        return seed

    def _save(self, state: Mapping[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(state, indent=1, allow_nan=False) + "\n")
        os.replace(tmp, self.path)

    def state(self) -> dict[str, Any]:
        """The raw state, read under the lock."""
        with self._locked():
            return self._load()

    # -- operations ---------------------------------------------------------

    def deposit(self, amount: Any) -> dict[str, Any]:
        """Add fake money. Only $50 and $100 exist, by Jon's design."""
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise RequestError("a deposit must be $50 or $100")
        amount = float(amount)
        if amount not in DEPOSIT_AMOUNTS:
            raise RequestError("paper deposits are $50 or $100 at a time")
        with self._locked():
            state = self._load()
            state["cash"] = round(state["cash"] + amount, 2)
            state["deposits_total"] = round(state["deposits_total"] + amount, 2)
            self._save(state)
            return state

    def buy(self, ticker: str, amount_usd: float, price: float, reason: str) -> dict[str, Any]:
        """Buy ``amount_usd`` worth of ``ticker`` at ``price``; returns the trade."""
        ticker = ticker.strip().upper()
        if not math.isfinite(amount_usd) or amount_usd <= 0:
            raise RequestError("a buy needs an amount above zero")
        if not math.isfinite(price) or price <= 0:
            raise RequestError(f"no usable price for {ticker}")
        shares = _round_shares(amount_usd / price)
        if shares <= 0:
            raise RequestError(f"${amount_usd:g} buys no shares of {ticker} at {price:g}")
        with self._locked():
            state = self._load()
            if amount_usd > state["cash"] + 1e-9:
                raise RequestError(
                    f"not enough cash: ${amount_usd:,.2f} wanted, ${state['cash']:,.2f} held"
                )
            pos = state["positions"].get(ticker, {"shares": 0.0, "avg_cost": 0.0})
            total_shares = _round_shares(pos["shares"] + shares)
            avg_cost = (pos["shares"] * pos["avg_cost"] + shares * price) / total_shares
            state["positions"][ticker] = {
                "shares": total_shares,
                "avg_cost": round(avg_cost, 4),
                "last_price": round(price, 4),
            }
            state["cash"] = round(state["cash"] - amount_usd, 2)
            trade = self._record(state, "buy", ticker, shares, price, round(amount_usd, 2), reason)
            self._save(state)
            return trade

    def sell(self, ticker: str, shares: float | str, price: float, reason: str) -> dict[str, Any]:
        """Sell ``shares`` of ``ticker`` (or ``"all"``) at ``price``; returns the trade."""
        ticker = ticker.strip().upper()
        if not math.isfinite(price) or price <= 0:
            raise RequestError(f"no usable price for {ticker}")
        with self._locked():
            state = self._load()
            pos = state["positions"].get(ticker)
            if pos is None:
                raise RequestError(f"the account holds no {ticker} to sell")
            held = float(pos["shares"])
            if shares == "all":
                count = held
            elif isinstance(shares, (int, float)) and not isinstance(shares, bool):
                count = _round_shares(float(shares))
            else:
                raise RequestError("shares to sell must be a number or 'all'")
            if not math.isfinite(count) or count <= 0:
                raise RequestError("a sell needs a share count above zero")
            if count > held + 1e-9:
                raise RequestError(f"only {held:g} shares of {ticker} are held")
            count = min(count, held)
            proceeds = round(count * price, 2)
            remaining = _round_shares(held - count)
            if remaining <= 0:
                del state["positions"][ticker]
            else:
                pos["shares"] = remaining
                pos["last_price"] = round(price, 4)
            state["cash"] = round(state["cash"] + proceeds, 2)
            trade = self._record(state, "sell", ticker, count, price, proceeds, reason)
            self._save(state)
            return trade

    def _record(
        self,
        state: dict[str, Any],
        action: str,
        ticker: str,
        shares: float,
        price: float,
        amount: float,
        reason: str,
    ) -> dict[str, Any]:
        trade = {
            "id": uuid.uuid4().hex,
            "at": now_et().isoformat(timespec="seconds"),
            "action": action,
            "ticker": ticker,
            "shares": shares,
            "price": round(price, 4),
            "amount": amount,
            "reason": reason,
        }
        state["trades"].append(trade)
        return trade

    def record_session(self, note: str, trades_made: int) -> dict[str, Any]:
        """Remember the newest Hermes session for the app's account screen."""
        session = {
            "at": now_et().isoformat(timespec="seconds"),
            "note": note,
            "trades_made": trades_made,
        }
        with self._locked():
            state = self._load()
            state["last_session"] = session
            self._save(state)
        return session

    # -- reads --------------------------------------------------------------

    def held_tickers(self) -> list[str]:
        return sorted(self.state()["positions"])

    def trades(self, limit: int = 50) -> list[dict[str, Any]]:
        """The trade log, newest first."""
        entries = self.state()["trades"]
        return [dict(t) for t in reversed(entries[-limit:])] if limit > 0 else []

    def snapshot(
        self,
        quotes: Mapping[str, float],
        next_session_at: str | None = None,
    ) -> dict[str, Any]:
        """The account as the app shows it, valued at ``quotes``.

        A position with no fresh quote is valued at its last known price,
        and any fresh quote becomes the new last known price.
        """
        with self._locked():
            state = self._load()
            positions = []
            positions_value = 0.0
            changed = False
            for ticker in sorted(state["positions"]):
                pos = state["positions"][ticker]
                price = quotes.get(ticker, pos.get("last_price"))
                if price is None:
                    price = pos["avg_cost"]
                price = float(price)
                if ticker in quotes and pos.get("last_price") != round(price, 4):
                    pos["last_price"] = round(price, 4)
                    changed = True
                shares = float(pos["shares"])
                cost = shares * float(pos["avg_cost"])
                value = shares * price
                pnl = value - cost
                positions.append(
                    {
                        "ticker": ticker,
                        "shares": shares,
                        "avg_cost": float(pos["avg_cost"]),
                        "price": round(price, 4),
                        "value": round(value, 2),
                        "pnl": round(pnl, 2),
                        "pnl_pct": round(pnl / cost, 4) if cost else 0.0,
                    }
                )
                positions_value += value
            if changed:
                self._save(state)
        cash = round(float(state["cash"]), 2)
        total_value = round(cash + positions_value, 2)
        return {
            "cash": cash,
            "deposits_total": round(float(state["deposits_total"]), 2),
            "positions": positions,
            "positions_value": round(positions_value, 2),
            "total_value": total_value,
            "total_pnl": round(total_value - float(state["deposits_total"]), 2),
            "updated_at": now_et().isoformat(timespec="seconds"),
            "next_session_at": next_session_at,
            "last_session": state["last_session"],
            "watchlist": list(WATCHLIST),
        }


# -- live quotes ------------------------------------------------------------


def _fi(info: Any, name: str) -> float | None:
    """One fast-info field as a float, or None when yfinance won't say.

    yfinance's fast info varies by version — attribute on some, mapping on
    others, and any single field can be missing or raise — so every field
    is fetched defensively.
    """
    try:
        value = getattr(info, name, None)
        if value is None and isinstance(info, Mapping):
            value = info.get(name)
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def _fast_info(ticker: str) -> dict[str, float | None]:
    """Latest price and the day's shape from yfinance's fast info."""
    import yfinance as yf

    info = yf.Ticker(ticker).fast_info
    return {
        "price": _fi(info, "last_price"),
        "prev_close": _fi(info, "previous_close"),
        "day_open": _fi(info, "open"),
        "day_high": _fi(info, "day_high"),
        "day_low": _fi(info, "day_low"),
    }


def _daily_closes(ticker: str) -> list[float]:
    """Recent daily closes from the data layer, oldest first."""
    from trader.data import load_ticker

    bars = load_ticker(ticker, source="yahoo")
    return [float(c) for c in bars["close"]]


def get_quote_details(
    tickers: list[str],
    *,
    fast_info: Any = None,
    daily_closes: Any = None,
) -> dict[str, dict[str, float | None]]:
    """Live quotes: ``{ticker: {"price": ..., "change_pct": ..., ...}}``.

    Each entry carries the price, ``change_pct`` (the day move against the
    previous close, as a fraction) and the intraday fields ``day_open``,
    ``day_high``, ``day_low`` and ``range_pos`` — where the price sits in
    the day's range, 0 at the low and 1 at the high. The fast intraday
    price wins; the last daily close is the fallback, and a ticker priced
    from the fallback gets None for the intraday fields: they describe a
    live day, not a stale close. A ticker whose price cannot be found at
    all is left out rather than guessed. Never raises: one bad ticker must
    not sink the whole snapshot.
    """
    fast_info = fast_info or _fast_info
    daily_closes = daily_closes or _daily_closes
    out: dict[str, dict[str, float | None]] = {}
    for raw in tickers:
        ticker = raw.strip().upper()
        if ticker in out:
            continue
        price: float | None = None
        prev: float | None = None
        day_open: float | None = None
        day_high: float | None = None
        day_low: float | None = None
        try:
            info = fast_info(ticker)
            price, prev = info.get("price"), info.get("prev_close")
            if price is not None:
                day_open = info.get("day_open")
                day_high = info.get("day_high")
                day_low = info.get("day_low")
        except Exception:
            price = prev = None
        if price is None:
            try:
                closes = daily_closes(ticker)
                if closes:
                    price = closes[-1]
                    prev = closes[-2] if len(closes) > 1 else prev
            except Exception:
                price = None
        if price is None or not math.isfinite(price) or price <= 0:
            continue
        change = price / prev - 1 if prev else None
        range_pos: float | None = None
        if day_high is not None and day_low is not None and day_high > day_low:
            range_pos = round(min(1.0, max(0.0, (price - day_low) / (day_high - day_low))), 4)
        out[ticker] = {
            "price": float(price),
            "change_pct": change,
            "day_open": float(day_open) if day_open else None,
            "day_high": float(day_high) if day_high else None,
            "day_low": float(day_low) if day_low else None,
            "range_pos": range_pos,
        }
    return out


def get_quotes(tickers: list[str], **kwargs: Any) -> dict[str, float]:
    """Just the prices from :func:`get_quote_details`."""
    return prices_from_details(get_quote_details(tickers, **kwargs))


def prices_from_details(
    details: Mapping[str, Mapping[str, float | None]],
) -> dict[str, float]:
    """Flatten quote details to ``{ticker: price}``, dropping the priceless."""
    out: dict[str, float] = {}
    for ticker, detail in details.items():
        price = detail.get("price")
        if price is not None:
            out[ticker] = price
    return out
