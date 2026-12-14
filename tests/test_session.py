from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from trader.hermes import HermesClient
from trader.paper import PaperAccount
from trader.session import market_open, next_session_after, run_session

ET = ZoneInfo("America/New_York")
MON_0900 = datetime(2026, 12, 14, 9, 0, tzinfo=ET)  # a Monday

DETAILS: dict[str, dict[str, float | None]] = {
    "SPY": {"price": 500.0, "change_pct": 0.5},
    "QQQ": {"price": 400.0, "change_pct": -1.0},
    "AAPL": {"price": 250.0, "change_pct": 2.0},
    "MSFT": {"price": 400.0, "change_pct": 0.0},
    "NVDA": {"price": 200.0, "change_pct": 3.0},
    "AMZN": {"price": 200.0, "change_pct": 1.0},
    "GOOGL": {"price": 150.0, "change_pct": 0.2},
}


def quotes_fn(tickers: list[str]) -> dict[str, dict[str, float | None]]:
    return {t: DETAILS[t] for t in tickers if t in DETAILS}


def hermes_returning(payload: dict[str, Any]) -> HermesClient:
    return HermesClient(chat=lambda m, t: json.dumps(payload))


@pytest.fixture
def account(tmp_path: Path) -> PaperAccount:
    return PaperAccount(tmp_path / "state.json")


def session(account: PaperAccount, hermes: HermesClient) -> dict[str, Any]:
    return run_session(account, hermes, quotes_fn=quotes_fn, now=MON_0900)


# -- the schedule ---------------------------------------------------------------


def test_next_session_before_open() -> None:
    assert next_session_after(MON_0900) == datetime(2026, 12, 14, 9, 30, tzinfo=ET)
    early = datetime(2026, 12, 14, 7, 45, tzinfo=ET)
    assert next_session_after(early) == datetime(2026, 12, 14, 9, 30, tzinfo=ET)


def test_next_session_during_the_day() -> None:
    at_open = datetime(2026, 12, 14, 9, 30, tzinfo=ET)
    assert next_session_after(at_open) == datetime(2026, 12, 14, 10, 0, tzinfo=ET)
    mid = datetime(2026, 12, 14, 10, 7, tzinfo=ET)
    assert next_session_after(mid) == datetime(2026, 12, 14, 10, 30, tzinfo=ET)
    late = datetime(2026, 12, 14, 15, 45, tzinfo=ET)
    assert next_session_after(late) == datetime(2026, 12, 14, 16, 0, tzinfo=ET)


def test_next_session_after_close() -> None:
    at_close = datetime(2026, 12, 14, 16, 0, tzinfo=ET)
    assert next_session_after(at_close) == datetime(2026, 12, 15, 9, 30, tzinfo=ET)
    evening = datetime(2026, 12, 14, 18, 20, tzinfo=ET)
    assert next_session_after(evening) == datetime(2026, 12, 15, 9, 30, tzinfo=ET)


def test_next_session_over_the_weekend() -> None:
    friday_evening = datetime(2026, 12, 18, 17, 0, tzinfo=ET)
    assert next_session_after(friday_evening) == datetime(2026, 12, 21, 9, 30, tzinfo=ET)
    saturday = datetime(2026, 12, 19, 12, 0, tzinfo=ET)
    assert next_session_after(saturday) == datetime(2026, 12, 21, 9, 30, tzinfo=ET)
    sunday = datetime(2026, 12, 20, 12, 0, tzinfo=ET)
    assert next_session_after(sunday) == datetime(2026, 12, 21, 9, 30, tzinfo=ET)


def test_market_open() -> None:
    assert market_open(datetime(2026, 12, 14, 10, 0, tzinfo=ET))
    assert not market_open(datetime(2026, 12, 14, 9, 0, tzinfo=ET))
    assert not market_open(datetime(2026, 12, 14, 16, 0, tzinfo=ET))
    assert not market_open(datetime(2026, 12, 19, 12, 0, tzinfo=ET))


# -- the runner -------------------------------------------------------------------


def test_empty_account_never_calls_hermes(account: PaperAccount) -> None:
    def forbidden(messages: list[dict[str, str]], timeout: float) -> str:
        raise AssertionError("Hermes must not be called for an empty account")

    out = session(account, HermesClient(chat=forbidden))
    assert out["executed"] == [] and out["decisions"] == []
    assert "add fake money" in out["note"]
    assert account.state()["last_session"]["note"] == out["note"]


def test_session_executes_valid_decisions(account: PaperAccount) -> None:
    account.deposit(100)
    hermes = hermes_returning(
        {
            "note": "Starting with the broad market.",
            "decisions": [
                {"action": "buy", "ticker": "SPY", "amount_usd": 80, "reason": "steady"},
                {"action": "buy", "ticker": "DOGE", "amount_usd": 10, "reason": "not allowed"},
                {"action": "sell", "ticker": "TSLA", "shares": "all", "reason": "not held"},
                {"action": "hold", "ticker": "QQQ", "reason": "waiting"},
            ],
        }
    )
    out = session(account, hermes)
    (trade,) = out["executed"]
    assert trade["ticker"] == "SPY" and trade["shares"] == 0.16 and trade["amount"] == 80.0
    assert out["decisions"][0]["ticker"] == "SPY"  # raw parsed decisions are reported
    state = account.state()
    assert state["cash"] == 20.0 and state["positions"]["SPY"]["shares"] == 0.16
    assert state["last_session"]["trades_made"] == 1
    assert "Skipped" in out["note"] and "DOGE" in out["note"] and "TSLA" in out["note"]


def test_session_skips_overspend(account: PaperAccount) -> None:
    account.deposit(100)
    hermes = hermes_returning(
        {
            "note": "Going big.",
            "decisions": [
                {"action": "buy", "ticker": "SPY", "amount_usd": 150, "reason": "greedy"},
                {"action": "buy", "ticker": "SPY", "amount_usd": 60, "reason": "fits"},
                {"action": "buy", "ticker": "QQQ", "amount_usd": 60, "reason": "no cash left"},
            ],
        }
    )
    out = session(account, hermes)
    assert [t["amount"] for t in out["executed"]] == [60.0]
    assert "not enough cash" in out["note"]
    assert account.state()["cash"] == 40.0


def test_session_caps_at_five_trades(account: PaperAccount) -> None:
    account.deposit(100)
    decisions = [
        {"action": "buy", "ticker": t, "amount_usd": 10, "reason": "spread"}
        for t in ("SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL")
    ]
    out = session(account, hermes_returning({"note": "Spreading out.", "decisions": decisions}))
    assert len(out["executed"]) == 5
    assert "session limit" in out["note"]
    assert account.state()["cash"] == 50.0


def test_session_sells(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 100.0, 500.0, "earlier")  # 0.2 shares
    hermes = hermes_returning(
        {
            "note": "Taking some off.",
            "decisions": [
                {"action": "sell", "ticker": "SPY", "shares": 0.5, "reason": "too many"},
                {"action": "sell", "ticker": "SPY", "shares": 0.1, "reason": "trim"},
                {"action": "sell", "ticker": "SPY", "shares": "all", "reason": "the rest"},
            ],
        }
    )
    out = session(account, hermes)
    assert [t["shares"] for t in out["executed"]] == [0.1, 0.1]
    assert "only 0.2 shares held" in out["note"]
    state = account.state()
    assert state["positions"] == {} and state["cash"] == 100.0


def test_session_hermes_unreachable(account: PaperAccount) -> None:
    account.deposit(50)

    def down(messages: list[dict[str, str]], timeout: float) -> str:
        raise ConnectionError("athena is off")

    out = session(account, HermesClient(chat=down))
    assert out["executed"] == [] and out["decisions"] == []
    assert "couldn't be reached" in out["note"]
    assert account.state()["cash"] == 50.0
    assert account.state()["last_session"]["trades_made"] == 0


def test_session_hermes_garbage_reply(account: PaperAccount) -> None:
    account.deposit(50)
    out = session(account, HermesClient(chat=lambda m, t: "buy everything lol"))
    assert out["executed"] == [] and "couldn't be reached" in out["note"]


def test_session_context_shows_the_account(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 50.0, 400.0, "earlier")
    seen: dict[str, Any] = {}

    def chat(messages: list[dict[str, str]], timeout: float) -> str:
        seen["context"] = json.loads(messages[1]["content"])
        return json.dumps({"note": "Watching.", "decisions": []})

    session(account, HermesClient(chat=chat))
    ctx = seen["context"]
    assert ctx["cash"] == 50.0 and ctx["deposits_total"] == 100.0
    assert ctx["market_open"] is False  # 09:00 ET is before the open
    (pos,) = ctx["positions"]
    assert pos["ticker"] == "SPY" and pos["price"] == 500.0 and pos["pnl_pct"] == 0.25
    assert ctx["watchlist"]["SPY"] == {
        "price": 500.0,
        "change_pct": 0.5,
        "day_open": None,
        "day_high": None,
        "day_low": None,
        "range_pos": None,
    }
    assert ctx["recent_trades"][0]["ticker"] == "SPY"


def test_session_context_carries_intraday_stats(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 50.0, 400.0, "earlier")
    details: dict[str, dict[str, float | None]] = {
        "SPY": {
            "price": 500.0,
            "change_pct": 0.005,
            "day_open": 498.0,
            "day_high": 505.0,
            "day_low": 496.0,
            "range_pos": 0.44,
        },
        "NVDA": {
            "price": 200.0,
            "change_pct": 0.03,
            "day_open": 194.0,
            "day_high": 202.0,
            "day_low": 193.0,
            "range_pos": 0.78,
        },
    }
    seen: dict[str, Any] = {}

    def chat(messages: list[dict[str, str]], timeout: float) -> str:
        seen["context"] = json.loads(messages[1]["content"])
        return json.dumps({"note": "Watching.", "decisions": []})

    run_session(
        account,
        HermesClient(chat=chat),
        quotes_fn=lambda tickers: {t: details[t] for t in tickers if t in details},
        now=MON_0900,
    )
    ctx = seen["context"]
    nvda = ctx["watchlist"]["NVDA"]
    assert nvda["change_pct"] == 0.03 and nvda["range_pos"] == 0.78
    assert nvda["day_open"] == 194.0 and nvda["day_high"] == 202.0 and nvda["day_low"] == 193.0
    (pos,) = ctx["positions"]
    assert pos["ticker"] == "SPY" and pos["range_pos"] == 0.44 and pos["day_low"] == 496.0


def test_session_exits_spy_for_the_days_mover(account: PaperAccount) -> None:
    """Under the day-trader mandate plumbing, an exit and a fresh buy both fill."""
    account.deposit(100)
    account.buy("SPY", 100.0, 500.0, "parked earlier")  # 0.2 shares, no cash left
    hermes = hermes_returning(
        {
            "note": "NVDA is today's strongest mover; SPY is flat, so I'm swapping.",
            "decisions": [
                {
                    "action": "sell",
                    "ticker": "SPY",
                    "shares": "all",
                    "reason": "flat while others run",
                },
                {
                    "action": "buy",
                    "ticker": "NVDA",
                    "amount_usd": 90,
                    "reason": "strongest move today",
                },
            ],
        }
    )
    out = session(account, hermes)
    assert [(t["action"], t["ticker"]) for t in out["executed"]] == [
        ("sell", "SPY"),
        ("buy", "NVDA"),
    ]
    state = account.state()
    assert "SPY" not in state["positions"]
    assert state["positions"]["NVDA"]["shares"] == 0.45  # $90 at $200
    assert state["cash"] == 10.0
    assert state["last_session"]["trades_made"] == 2
