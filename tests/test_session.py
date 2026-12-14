"""Playbook v2 sessions: code exits first, gated buys, code sizing, breakers.

Hermes is faked with canned replies and the market with canned quotes and
canned signal snapshots, so every path is deterministic. Sessions run at
10:30 ET on a Monday, inside the entry window, unless a test says otherwise.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from trader.hermes import HermesClient
from trader.paper import PaperAccount
from trader.session import (
    DAILY_LOSS_REASON,
    EMPTY_NOTE,
    FLATTEN_REASON,
    HALT_NOTE,
    NO_CANDIDATES_NOTE,
    STOP_REASON,
    TARGET_REASON,
    TIME_REASON,
    VWAP_REASON,
    _flatten_due,
    build_context,
    market_open,
    next_session_after,
    qualified_candidates,
    run_session,
)

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 10, 30, tzinfo=ET)  # a Monday, entry window open

# price, day_low, day_high, previous_close — the canned live market.
DETAILS = {
    "SPY": (500.0, 490.0, 505.0, 495.0),
    "QQQ": (400.0, 395.0, 402.0, 398.0),
    "AAPL": (250.0, 245.0, 252.0, 248.0),
    "MSFT": (400.0, 390.0, 405.0, 395.0),
    "NVDA": (200.0, 180.0, 205.0, 190.0),
    "AMZN": (200.0, 195.0, 202.0, 198.0),
    "GOOGL": (150.0, 148.0, 152.0, 149.0),
}


def quotes(tickers):
    out = {}
    for t in tickers:
        if t not in DETAILS:
            continue
        price, low, high, prev = DETAILS[t]
        out[t] = {
            "price": price,
            "day_low": low,
            "day_high": high,
            "previous_close": prev,
            "change_pct": price / prev - 1.0,
            "range_pos": (price - low) / (high - low),
        }
    return out


def quotes_at(prices):
    def fn(tickers):
        return {
            t: {"price": prices[t], "previous_close": prices[t]} for t in tickers if t in prices
        }

    return fn


def make_signal(ticker, price, vwap, *, rank=1, rvol=1.5, band=0.001):
    day_open = price / 1.02
    return {
        "ticker": ticker,
        "price": float(price),
        "day_open": day_open,
        "vwap": float(vwap),
        "volume_today": 1_000_000.0,
        "ret_from_open": price / day_open - 1.0,
        "rs": 0.01,
        "rs_rank": rank,
        "rvol": rvol,
        "band_pct": band,
    }


def signals_from(mapping):
    def fn(tickers, now):
        return {t: mapping[t] for t in tickers if t in mapping}

    return fn


SPY_QUALIFIED = {"SPY": make_signal("SPY", 500.0, 495.0)}


def session(account, hermes, *, signals=None, now=NOW, quotes_fn=quotes):
    return run_session(
        account,
        hermes,
        quotes_fn=quotes_fn,
        signals_fn=signals_from(signals or {}),
        now=now,
    )


class FakeHermes(HermesClient):
    def __init__(self, payload):
        self.payload = payload

    def chat(self, messages, timeout=120):
        return json.dumps(self.payload)


class QueueHermes(HermesClient):
    def __init__(self, payloads):
        self.payloads = list(payloads)

    def chat(self, messages, timeout=120):
        return json.dumps(self.payloads.pop(0))


def forbidden_chat(messages, timeout=120):
    raise AssertionError("Hermes must not be consulted")


def reply(*decisions, note="Acting on the plan."):
    return {"note": note, "decisions": list(decisions)}


def buy(ticker, amount):
    return {"action": "buy", "ticker": ticker, "amount_usd": amount, "reason": "the setup"}


def sell(ticker, shares="all"):
    return {"action": "sell", "ticker": ticker, "shares": shares, "reason": "the move is over"}


def seed(account, *, cash=None, day_start=None, peak=None):
    """Rewrite risk bookkeeping in the state file, as a prior day left it."""
    state = account.state()
    if cash is not None:
        state["cash"] = cash
    if day_start is not None:
        state["risk"]["day_start_value"] = day_start
    if peak is not None:
        state["peak_value"] = peak
    account.path.write_text(json.dumps(state))


# --------------------------------------------------------------- scheduling


def at(hour, minute=0, day=14):
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def test_next_session_rounds_up_to_the_half_hour():
    assert next_session_after(at(9, 0)) == at(9, 30)
    assert next_session_after(at(9, 30)) == at(10, 0)
    assert next_session_after(at(15, 45)) == at(16, 0)


def test_next_session_rolls_to_the_next_weekday():
    assert next_session_after(at(16, 0)) == at(9, 30, day=15)
    friday_close = datetime(2026, 12, 18, 16, 0, tzinfo=ET)
    assert next_session_after(friday_close) == datetime(2026, 12, 21, 9, 30, tzinfo=ET)


def test_market_open_window():
    assert market_open(at(9, 30))
    assert market_open(at(15, 59))
    assert not market_open(at(9, 29))
    assert not market_open(at(16, 0))
    assert not market_open(datetime(2026, 12, 19, 12, 0, tzinfo=ET))  # Saturday


def test_flatten_due_after_1555_until_marked(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    assert not _flatten_due(account, at(15, 54))
    assert _flatten_due(account, at(15, 55))
    assert _flatten_due(account, at(16, 30))
    account.mark_flattened(at(15, 55))
    assert not _flatten_due(account, at(16, 30))
    saturday = datetime(2026, 12, 19, 16, 30, tzinfo=ET)
    assert not _flatten_due(account, saturday)


# ------------------------------------------------------------------ basics


def test_empty_account_never_calls_hermes(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    out = session(account, HermesClient(chat=forbidden_chat))
    assert out["note"] == EMPTY_NOTE
    assert out["executed"] == []


def test_session_buys_a_qualified_candidate_at_the_code_size(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = session(account, FakeHermes(reply(buy("SPY", 80))), signals=SPY_QUALIFIED)
    (trade,) = out["executed"]
    # Risk size is $100 (1% of $100 over a $5 risk per share = 0.2 shares);
    # the 25%-of-account position cap binds first: $25, whatever Hermes asked.
    assert trade["amount"] == 25.0
    assert trade["shares"] == 0.05
    position = account.state()["positions"]["SPY"]
    assert position["entry_price"] == 500.25  # the quote plus 5bp of slippage (v3)
    assert position["stop_price"] == 495.0  # the VWAP at entry
    assert position["risk_per_share"] == 5.25  # measured from the slipped fill, not the quote
    assert account.state()["cash"] == 75.0
    record = account.state()["last_session"]
    assert record["qualified"] == ["SPY"]
    assert record["code_exits"] == []


def test_session_rejects_a_buy_that_is_not_qualified(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = session(
        account,
        FakeHermes(reply(buy("NVDA", 50), buy("SPY", 50))),
        signals=SPY_QUALIFIED,
    )
    assert [t["ticker"] for t in out["executed"]] == ["SPY"]
    assert "not a qualified candidate" in out["note"]


def test_session_overspend_is_sized_down_not_rejected(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = session(account, FakeHermes(reply(buy("SPY", 150))), signals=SPY_QUALIFIED)
    assert out["executed"][0]["amount"] == 25.0
    assert "not enough cash" not in out["note"]


def test_session_skips_unusable_decisions(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 100, 500, "test setup", stop_price=495, entry_at=NOW.isoformat())
    hermes = FakeHermes(
        reply(
            sell("TSLA"),  # not held
            {"action": "hold", "ticker": "QQQ", "reason": "waiting"},
        )
    )
    out = session(account, hermes)
    assert out["executed"] == []
    assert "not held" in out["note"]


def test_no_candidates_means_hermes_is_not_consulted(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(50)
    out = session(account, HermesClient(chat=forbidden_chat))
    assert out["note"] == NO_CANDIDATES_NOTE
    assert out["executed"] == []


def test_session_sells_stay_free_of_the_gates(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 100, 500, "test setup", stop_price=495, entry_at=NOW.isoformat())
    out = session(account, FakeHermes(reply(sell("SPY", 0.1), sell("SPY", 5))))
    (trade,) = out["executed"]
    assert trade["shares"] == 0.1
    assert trade["amount"] == 49.98  # sold at 499.75: the quote minus 5bp of slippage (v3)
    assert account.state()["positions"]["SPY"]["shares"] == pytest.approx(0.1)
    assert "only" in out["note"]  # the oversell was skipped with its reason


def test_session_exits_spy_for_the_days_qualified_mover(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 100, 500, "test setup", stop_price=495, entry_at=NOW.isoformat())
    signals = {"NVDA": make_signal("NVDA", 200.0, 190.0)}
    out = session(account, FakeHermes(reply(sell("SPY"), buy("NVDA", 90))), signals=signals)
    assert [t["ticker"] for t in out["executed"]] == ["SPY", "NVDA"]
    positions = account.state()["positions"]
    assert "SPY" not in positions
    # NVDA risk per share is $10 (200 over a 190 VWAP): 1% of $100 buys 0.1.
    assert positions["NVDA"]["shares"] == pytest.approx(0.1)
    # The SPY sale filled at 499.75 (5bp slippage), so $0.05 stayed with the house.
    assert account.state()["cash"] == pytest.approx(79.95)


# ------------------------------------------------------------------ sizing


def test_risk_based_size_with_a_wide_stop(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    signals = {"SPY": make_signal("SPY", 500.0, 450.0)}  # $50 risk per share
    out = session(account, FakeHermes(reply(buy("SPY", 1000))), signals=signals)
    # 1% of $100 = $1 of risk over $50/share = 0.02 shares = $10.
    assert out["executed"][0]["amount"] == 10.0


def test_half_risk_once_peak_drawdown_passes_ten_percent(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.snapshot({})
    seed(account, peak=112.0)  # the account is 10.7% below its peak
    signals = {"SPY": make_signal("SPY", 500.0, 450.0)}
    out = session(account, FakeHermes(reply(buy("SPY", 1000))), signals=signals)
    assert out["executed"][0]["amount"] == 5.0


def test_invested_cap_keeps_half_the_account_in_cash(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("QQQ", 40, 400, "test setup", stop_price=396, entry_at=NOW.isoformat())
    out = session(account, FakeHermes(reply(buy("SPY", 1000))), signals=SPY_QUALIFIED)
    # $40 already invested of a $100 account: only $10 of room under the 50% cap.
    assert out["executed"][0]["amount"] == 10.0


def test_position_limit_of_two(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    signals = {
        "SPY": make_signal("SPY", 500.0, 495.0, rank=1),
        "QQQ": make_signal("QQQ", 400.0, 396.0, rank=2),
        "AAPL": make_signal("AAPL", 250.0, 247.5, rank=3),
    }
    out = session(
        account,
        FakeHermes(reply(buy("SPY", 1000), buy("QQQ", 1000), buy("AAPL", 1000))),
        signals=signals,
    )
    assert [t["ticker"] for t in out["executed"]] == ["SPY", "QQQ"]
    assert "position limit of 2" in out["note"]


def test_daily_limit_of_three_new_buys(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    hermes = QueueHermes(
        [
            reply(buy("SPY", 50)),
            reply(sell("SPY"), buy("SPY", 50)),
            reply(sell("SPY"), buy("SPY", 50)),
            reply(sell("SPY"), buy("SPY", 50)),
        ]
    )
    out = {}
    for hour, minute in [(10, 30), (11, 0), (11, 30), (12, 0)]:
        out = session(account, hermes, signals=SPY_QUALIFIED, now=at(hour, minute))
    assert [t["action"] for t in out["executed"]] == ["sell"]
    assert "daily limit of 3 new buys" in out["note"]
    assert account.state()["risk"]["buys_today"] == 3


# --------------------------------------------------------------- code exits


def held_account(tmp_path, **buy_kwargs):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup", entry_at=NOW.isoformat(), **buy_kwargs)
    return account


def test_stop_loss_exit_fires_before_hermes(tmp_path):
    account = held_account(tmp_path, stop_price=495, entry_vwap=495)
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals={"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)},
    )
    (trade,) = out["executed"]
    assert trade["reason"] == STOP_REASON
    assert account.state()["risk"]["stopped_out"] == ["SPY"]
    assert account.state()["last_session"]["code_exits"] == [{"ticker": "SPY", "rule": "stop"}]


def test_vwap_loss_exit(tmp_path):
    account = held_account(tmp_path, stop_price=480, entry_vwap=495)
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        quotes_fn=quotes_at({"SPY": 502.0}),
        signals={"SPY": make_signal("SPY", 502.0, 505.0, rank=5)},
    )
    (trade,) = out["executed"]
    assert trade["reason"] == VWAP_REASON
    assert account.state()["last_session"]["code_exits"] == [{"ticker": "SPY", "rule": "vwap"}]


def test_profit_target_exit(tmp_path):
    account = held_account(tmp_path, stop_price=495)
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        quotes_fn=quotes_at({"SPY": 511.0}),  # entry 500 + 2R (2 x $5) = 510
    )
    (trade,) = out["executed"]
    assert trade["reason"] == TARGET_REASON


def test_time_stop_exit(tmp_path):
    early = (NOW - timedelta(minutes=100)).isoformat()
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup", stop_price=490, entry_at=early)
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        quotes_fn=quotes_at({"SPY": 505.0}),  # +$5 is less than +1R ($10)
    )
    (trade,) = out["executed"]
    assert trade["reason"] == TIME_REASON


def test_time_stop_spares_a_position_past_one_r(tmp_path):
    early = (NOW - timedelta(minutes=100)).isoformat()
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup", stop_price=490, entry_at=early)
    out = session(
        account,
        FakeHermes(reply({"action": "hold", "ticker": "SPY", "reason": "let it run"})),
        quotes_fn=quotes_at({"SPY": 515.0}),  # +$15 is past +1R, short of +2R
    )
    assert out["executed"] == []
    assert "SPY" in account.state()["positions"]


def test_session_at_1555_flattens_and_reports_the_day_done(tmp_path):
    account = held_account(tmp_path, stop_price=495)
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        now=at(15, 56),
    )
    (trade,) = out["executed"]
    assert trade["reason"] == FLATTEN_REASON
    assert "trading day is done" in out["note"]
    assert account.state()["risk"]["flattened_day"] == "2026-12-14"


def test_flatten_cli_sells_everything(tmp_path, monkeypatch, capsys):
    from trader.cli import main

    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup", stop_price=495)
    monkeypatch.setattr("trader.paper.get_quotes", lambda tickers: {"SPY": 500.0})
    assert main(["paper", "--state", str(tmp_path / "paper.json"), "flatten"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["flattened"][0]["reason"] == FLATTEN_REASON
    assert payload["snapshot"]["positions"] == []


# ----------------------------------------------------------------- breakers


def test_two_percent_day_blocks_buys_but_not_sells(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.snapshot({})
    seed(account, cash=97.5)  # the day is down 2.5% from its start
    account.buy("SPY", 25, 500, "test setup", stop_price=495, entry_at=NOW.isoformat())
    out = session(account, FakeHermes(reply(buy("SPY", 10), sell("SPY"))), signals=SPY_QUALIFIED)
    assert [t["action"] for t in out["executed"]] == ["sell"]
    assert "daily loss limit blocks new buys" in out["note"]
    assert "down 2%" in out["note"]


def test_three_percent_day_flattens_immediately(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.snapshot({})
    account.buy("SPY", 25, 500, "test setup", stop_price=495, entry_at=NOW.isoformat())
    out = session(
        account,
        HermesClient(chat=forbidden_chat),
        quotes_fn=quotes_at({"SPY": 400.0}),  # the day is down 5%
    )
    (trade,) = out["executed"]
    assert trade["reason"] == DAILY_LOSS_REASON
    assert "down 3%" in out["note"]
    risk = account.state()["risk"]
    assert risk["stopped_out"] == ["SPY"]
    assert risk["buys_blocked"] is True


def test_a_stopped_out_ticker_cannot_be_rebought_today(tmp_path):
    account = held_account(tmp_path, stop_price=495)
    session(account, FakeHermes(reply()), quotes_fn=quotes_at({"SPY": 494.0}))
    out = session(account, FakeHermes(reply(buy("SPY", 50))), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert "stopped out earlier today" in out["note"]


def test_twenty_percent_drawdown_halts_until_a_deposit(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.deposit(100)
    account.snapshot({})
    seed(account, cash=150.0, day_start=150.0, peak=250.0)  # 40% below the peak
    out = session(account, HermesClient(chat=forbidden_chat), signals=SPY_QUALIFIED)
    assert out["note"] == HALT_NOTE
    assert out["executed"] == []
    assert account.state()["halted"] is True

    account.deposit(50)
    state = account.state()
    assert state["halted"] is False
    assert state["peak_value"] == 200.0  # re-based on the post-deposit total


# ------------------------------------------------------------ legacy & misc


def test_legacy_positions_are_backfilled_at_the_first_v2_session(tmp_path):
    path = tmp_path / "paper.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "cash": 20.0,
                "deposits_total": 100.0,
                "positions": {"SPY": {"shares": 0.16, "avg_cost": 500.0, "last_price": 500.0}},
                "trades": [],
                "last_session": None,
            }
        )
    )
    account = PaperAccount(path)
    out = session(account, FakeHermes(reply({"action": "hold", "ticker": "SPY", "reason": "ok"})))
    position = account.state()["positions"]["SPY"]
    assert position["entry_price"] == 500.0
    assert position["stop_price"] == 495.0
    assert position["risk_per_share"] == 5.0
    assert position["entry_at"] == NOW.isoformat()
    assert "Picked up existing positions" in out["note"]
    assert out["executed"] == []  # the backfilled stop does not fire at cost


def test_hermes_unreachable_is_a_quiet_session(tmp_path):
    def down(messages, timeout=120):
        raise ConnectionError("no route")

    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(50)
    out = session(account, HermesClient(chat=down), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert "couldn't be reached" in out["note"]


def test_hermes_garbage_is_a_quiet_session(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(50)
    out = session(
        account, HermesClient(chat=lambda m, timeout=120: "not json"), signals=SPY_QUALIFIED
    )
    assert out["executed"] == []
    assert "couldn't be reached" in out["note"]


def test_context_carries_candidates_positions_and_risk(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 50, 495, "test setup", stop_price=490.05, entry_at=NOW.isoformat())
    state = account.state()
    snapshot = account.snapshot({"SPY": 500.0})
    signals = dict(SPY_QUALIFIED)
    signals["NVDA"] = make_signal("NVDA", 200.0, 190.0, rank=2)
    risk = {"day_pnl_pct": 0.0, "drawdown_pct": 0.0, "buys_today": 0, "buys_blocked": False}
    ctx = build_context(
        state,
        snapshot,
        quotes(["SPY", "NVDA"]),
        NOW,
        candidates=qualified_candidates(signals, NOW),
        risk=risk,
        raw_positions=state["positions"],
        signals=signals,
    )
    (candidate,) = [c for c in ctx["qualified_candidates"] if c["ticker"] == "SPY"]
    assert candidate["rs_rank"] == 1
    (position,) = ctx["positions"]
    assert position["entry_price"] == 495.0
    assert position["stop_price"] == 490.05
    assert position["r_multiple"] == pytest.approx(5.0 / 4.95, abs=1e-3)  # rounded to 4dp
    assert position["vwap"] == 495.0
    assert ctx["risk"] == {
        "day_pnl_pct": 0.0,
        "peak_drawdown_pct": 0.0,
        "buys_today": 0,
        "buys_blocked": False,
        "max_positions": 2,
        "max_buys_per_day": 3,
    }
    assert ctx["watchlist"]["NVDA"] == {
        "price": 200.0,
        "change_pct": pytest.approx(200.0 / 190.0 - 1.0),
        "day_open": None,
        "range_pos": pytest.approx((200.0 - 180.0) / (205.0 - 180.0)),
        "day_low": 180.0,
        "day_high": 205.0,
    }
