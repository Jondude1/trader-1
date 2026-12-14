from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from trader.hermes import HermesClient, HermesError, parse_reply

BUY = {"action": "buy", "ticker": "spy", "amount_usd": 50, "reason": "broad and steady"}
SELL_ALL = {"action": "sell", "ticker": "TSLA", "shares": "all", "reason": "trimming"}
HOLD = {"action": "hold", "ticker": "SPY", "reason": "no edge today"}


def reply(**overrides: Any) -> str:
    data: dict[str, Any] = {"note": "A steady session.", "decisions": [BUY, SELL_ALL, HOLD]}
    data.update(overrides)
    return json.dumps(data)


def test_parse_clean_json() -> None:
    out = parse_reply(reply())
    assert out["note"] == "A steady session."
    buy, sell, hold = out["decisions"]
    assert buy == {
        "action": "buy",
        "ticker": "SPY",
        "amount_usd": 50.0,
        "reason": "broad and steady",
    }
    assert sell["shares"] == "all"
    assert hold == {"action": "hold", "ticker": "SPY", "reason": "no edge today"}


def test_parse_fenced_json() -> None:
    out = parse_reply(f"Sure thing:\n```json\n{reply()}\n```\n")
    assert out["note"] == "A steady session." and len(out["decisions"]) == 3


def test_parse_prose_around_json() -> None:
    out = parse_reply(f"Here are my decisions: {reply()} — done.")
    assert out["decisions"][0]["ticker"] == "SPY"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "no json here",
        "[1, 2, 3]",
        "{not json}",
        json.dumps({"decisions": []}),  # no note
        json.dumps({"note": "x", "decisions": {}}),  # decisions not a list
        json.dumps({"note": "x", "decisions": ["buy SPY"]}),  # decision not an object
        json.dumps({"note": "x", "decisions": [{"action": "short", "ticker": "SPY"}]}),
        json.dumps({"note": "x", "decisions": [{"action": "buy", "ticker": "SPY"}]}),
        json.dumps(
            {"note": "x", "decisions": [{"action": "buy", "ticker": "SPY", "amount_usd": "50"}]}
        ),
        json.dumps(
            {"note": "x", "decisions": [{"action": "sell", "ticker": "SPY", "shares": "lots"}]}
        ),
        json.dumps({"note": "x", "decisions": [{"action": "hold", "ticker": 3}]}),
    ],
)
def test_parse_rejects_garbage(text: str) -> None:
    with pytest.raises(HermesError):
        parse_reply(text)


def test_decide_sends_context_and_parses() -> None:
    seen: dict[str, Any] = {}

    def chat(messages: list[dict[str, str]], timeout: float) -> str:
        seen["messages"] = messages
        seen["timeout"] = timeout
        return reply()

    client = HermesClient(chat=chat)
    context = {"cash": 100.0, "positions": [], "watchlist": {"SPY": {"price": 500.0}}}
    out = client.decide(context)
    assert out["note"] == "A steady session."
    system, user = seen["messages"]
    assert system["role"] == "system" and "PAPER account" in system["content"]
    assert "ONLY a JSON object" in system["content"]
    # The Playbook v2 mandate: Hermes ranks or vetoes what code qualified;
    # it originates nothing and its amounts are only caps.
    assert "ranking layer" in system["content"]
    assert "qualified_candidates" in system["content"]
    assert "only a cap" in system["content"]
    assert json.loads(user["content"]) == context
    assert seen["timeout"] == 120


def test_decide_wraps_chat_failures() -> None:
    def down(messages: list[dict[str, str]], timeout: float) -> str:
        raise ConnectionError("nope")

    with pytest.raises(HermesError, match="could not be reached"):
        HermesClient(chat=down).decide({})


def test_decide_rejects_unusable_replies() -> None:
    client = HermesClient(chat=lambda m, t: "I think you should buy SPY.")
    with pytest.raises(HermesError):
        client.decide({})


class _FakeResponse(io.BytesIO):
    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_chat_posts_to_the_configured_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "hermes_config.json"
    config.write_text(
        json.dumps({"url": "http://hermes.invalid:8642/v1/", "model": "fake-model", "key": "fake"})
    )
    captured: dict[str, Any] = {}

    def fake_urlopen(request: Any, timeout: float) -> _FakeResponse:
        captured["url"] = request.full_url
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.data)
        captured["timeout"] = timeout
        payload = {"choices": [{"message": {"content": reply()}}]}
        return _FakeResponse(json.dumps(payload).encode())

    monkeypatch.setattr("trader.hermes.urllib.request.urlopen", fake_urlopen)
    out = HermesClient(config).decide({"cash": 0.0})
    assert out["note"] == "A steady session."
    assert captured["url"] == "http://hermes.invalid:8642/v1/chat/completions"
    assert captured["auth"] == "Bearer fake"
    assert captured["body"]["model"] == "fake-model"
    assert captured["timeout"] == 120


def test_missing_config_is_a_hermes_error(tmp_path: Path) -> None:
    client = HermesClient(tmp_path / "absent.json")
    with pytest.raises(HermesError, match="config could not be read"):
        client.decide({})
