"""Playbook v3: the guardian, slippage, the shadow race, the earnings veto.

Same fakes as the v2 session tests — canned quotes, canned signals, a
canned Hermes — so every path is deterministic. Sessions run at 10:30 ET
on a Monday unless a test says otherwise.
"""

from __future__ import annotations

import pytest

from tests.test_paper import call, make_api
from tests.test_session import (
    NOW,
    SPY_QUALIFIED,
    FakeHermes,
    at,
    buy,
    make_signal,
    quotes,
    quotes_at,
    reply,
    sell,
    session,
    signals_from,
)
from trader.paper import PaperAccount, fill_price, slippage_bps
from trader.session import (
    DAILY_LOSS_REASON,
    FLATTEN_REASON,
    STOP_REASON,
    guardian_check,
    next_wake,
    run_shadow_session,
)

# ------------------------------------------------------------------ slippage


def test_fill_price_moves_against_the_trader_by_five_bp() -> None:
    assert slippage_bps() == 5.0
    assert fill_price("buy", 500.0) == pytest.approx(500.25)
    assert fill_price("sell", 500.0) == pytest.approx(499.75)


def test_slippage_env_override_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADER_SLIPPAGE_BPS", "10")
    assert fill_price("buy", 500.0) == pytest.approx(500.5)
    assert fill_price("sell", 500.0) == pytest.approx(499.5)
    monkeypatch.setenv("TRADER_SLIPPAGE_BPS", "0")
    assert fill_price("buy", 500.0) == 500.0
    assert fill_price("sell", 500.0) == 500.0
    monkeypatch.setenv("TRADER_SLIPPAGE_BPS", "junk")
    assert fill_price("buy", 500.0) == pytest.approx(500.25)  # the default, not a crash


def test_a_round_trip_loses_about_two_cents_to_slippage(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.deposit(100)
    out = session(account, FakeHermes(reply(buy("SPY", 1000))), signals=SPY_QUALIFIED)
    (bought,) = out["executed"]
    assert bought["price"] == pytest.approx(500.25)  # paid up, not the 500 quote
    assert bought["amount"] == 50.0  # the 25% position cap on a $200 account
    out = session(
        account,
        FakeHermes(reply(sell("SPY"))),
        signals=SPY_QUALIFIED,
        now=at(11, 0),
    )
    (sold,) = out["executed"]
    assert sold["price"] == pytest.approx(499.75)  # and sold under the quote
    assert account.state()["cash"] == pytest.approx(199.98)
    assert 200.0 - account.state()["cash"] == pytest.approx(0.02)


def test_zero_slippage_restores_the_quote_as_the_fill(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TRADER_SLIPPAGE_BPS", "0")
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = session(account, FakeHermes(reply(buy("SPY", 80))), signals=SPY_QUALIFIED)
    assert out["executed"][0]["price"] == 500.0
    assert account.state()["positions"]["SPY"]["entry_price"] == 500.0


# ------------------------------------------------------------------ guardian


def held(tmp_path, **kwargs) -> PaperAccount:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup", entry_at=NOW.isoformat(), **kwargs)
    return account


def test_guardian_fires_a_stop_between_sessions_without_hermes(tmp_path) -> None:
    account = held(tmp_path, stop_price=495, entry_vwap=495)
    trades = guardian_check(
        account,
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)}),
        now=at(10, 35),  # five minutes after the 10:30 session slot
    )
    (trade,) = trades
    assert trade["reason"] == STOP_REASON
    assert trade["price"] == pytest.approx(494.0 * 0.9995)  # filled under the quote
    assert account.state()["positions"] == {}
    assert account.state()["risk"]["stopped_out"] == ["SPY"]
    # The guardian is not a session: no session record was written.
    assert account.state()["last_session"] is None
    assert [t["reason"] for t in account.trades()] == [STOP_REASON, "test setup"]


def test_guardian_leaves_a_healthy_position_alone(tmp_path) -> None:
    account = held(tmp_path, stop_price=495, entry_vwap=495)
    trades = guardian_check(
        account,
        quotes_fn=quotes_at({"SPY": 502.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 502.0, 498.0)}),
        now=at(10, 35),
    )
    assert trades == []
    assert "SPY" in account.state()["positions"]


def test_guardian_flattens_on_a_three_percent_day(tmp_path) -> None:
    account = held(tmp_path, stop_price=495)
    account.snapshot({"SPY": 500.0})  # fixes the day's start value at $100
    trades = guardian_check(
        account,
        quotes_fn=quotes_at({"SPY": 400.0}),  # the day is down 5%
        signals_fn=signals_from({}),
        now=at(10, 35),
    )
    (trade,) = trades
    assert trade["reason"] == DAILY_LOSS_REASON
    assert account.state()["positions"] == {}
    assert account.state()["risk"]["buys_blocked"] is True


def test_guardian_with_no_positions_is_a_no_op(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    trades = guardian_check(account, quotes_fn=quotes_at({}), signals_fn=signals_from({}), now=NOW)
    assert trades == []


def test_guardian_watches_the_shadow_book_too(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED)  # the shadow buys SPY
    shadow = account.shadow()
    assert "SPY" in shadow.state()["positions"]
    trades = guardian_check(
        shadow,
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)}),
        now=at(10, 35),
    )
    assert [t["reason"] for t in trades] == [STOP_REASON]
    assert shadow.state()["positions"] == {}


# ------------------------------------------------------------- loop schedule


def test_next_wake_is_the_guardian_tick_while_positions_are_open(tmp_path) -> None:
    account = held(tmp_path, stop_price=495)
    assert next_wake(account, at(10, 32)) == at(10, 37)


def test_next_wake_is_the_session_slot_when_flat(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    assert next_wake(account, at(10, 32)) == at(11, 0)


def test_next_wake_targets_the_flatten_before_the_close(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    assert next_wake(account, at(15, 50)) == at(15, 55)
    assert next_wake(account, at(16, 30)) == at(16, 30)  # the flatten is due now


# ------------------------------------------------------------- race & shadow


def test_race_starts_flat_from_the_real_accounts_value(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup")
    assert account.ensure_race(100.0, 500.0, NOW) is True
    race = account.race_state()
    assert race is not None
    assert race["start_date"] == "2026-12-14"
    assert race["start_value"] == 100.0
    assert race["spy_shares"] == pytest.approx(0.2)
    shadow = account.shadow()
    assert shadow.state()["cash"] == 100.0
    assert shadow.state()["deposits_total"] == 100.0
    assert account.ensure_race(100.0, 500.0, NOW) is False  # it starts once


def test_race_start_waits_for_a_spy_price(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    assert account.ensure_race(100.0, None, NOW) is False
    assert account.race_state() is None


def test_shadow_buys_the_top_candidate_at_the_identical_size(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    signals = {
        "SPY": make_signal("SPY", 500.0, 495.0, rank=1),
        "NVDA": make_signal("NVDA", 200.0, 190.0, rank=2),
    }
    out = session(account, FakeHermes(reply()), signals=signals)  # Hermes passes
    assert out["executed"] == []  # the real account did nothing
    assert account.state()["positions"] == {}
    shadow = account.shadow()
    position = shadow.state()["positions"]["SPY"]  # the top candidate, not NVDA
    assert position["shares"] == 0.05  # the same $25 the code would size for Hermes
    assert position["entry_price"] == pytest.approx(500.25)  # slippage applies here too
    assert position["stop_price"] == 495.0
    assert shadow.state()["cash"] == 75.0
    (trade,) = shadow.trades()
    assert trade["action"] == "buy" and "Shadow" in trade["reason"]
    assert account.trades() == []  # the real trade log stays Hermes's


def test_shadow_takes_the_same_code_exits(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED)
    shadow = account.shadow()
    assert "SPY" in shadow.state()["positions"]
    out = run_shadow_session(
        account,
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)}),
        now=at(11, 0),
    )
    assert [t["reason"] for t in out["trades"]] == [STOP_REASON]
    assert shadow.state()["positions"] == {}


def test_shadow_flattens_at_the_close(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED)
    out = run_shadow_session(account, quotes_fn=quotes, signals_fn=signals_from({}), now=at(15, 56))
    assert [t["reason"] for t in out["trades"]] == [FLATTEN_REASON]
    assert account.shadow().state()["positions"] == {}
    assert account.shadow().state()["risk"]["flattened_day"] == "2026-12-14"


def test_deposits_are_mirrored_into_both_rival_lines(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.ensure_race(100.0, 500.0, NOW)
    account.deposit(50)
    account.mirror_deposit(50.0, 400.0)  # SPY was at 400 when the deposit landed
    race = account.race_state()
    assert race is not None
    assert race["deposits"] == 50.0
    assert race["spy_shares"] == pytest.approx(0.2 + 50.0 / 400.0)
    assert race["spy_cost"] == 150.0
    assert account.shadow().state()["cash"] == 150.0


def test_scorecard_marks_the_spy_line_at_the_current_price(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.ensure_race(100.0, 500.0, NOW)
    account.deposit(50)
    account.mirror_deposit(50.0, 400.0)
    card = account.scorecard({"SPY": 600.0})
    assert card["race_start_date"] == "2026-12-14"
    assert card["window_days"] == 60
    assert card["trading_days"] == 0
    assert card["real"] == {"value": 150.0, "return_pct": 0.0}
    assert card["shadow"] == {"value": 150.0, "return_pct": 0.0}
    # 0.325 shares bought at 500 then 400, now marked at 600: +30%, a fraction.
    assert card["spy_hold"] == {"value": 195.0, "return_pct": pytest.approx(0.3)}


def test_scorecard_counts_distinct_session_days(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED)
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED, now=at(11, 0))
    assert account.scorecard({"SPY": 500.0})["trading_days"] == 1  # same day, twice
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED, now=at(10, 30, day=15))
    assert account.scorecard({"SPY": 500.0})["trading_days"] == 2


def test_scorecard_before_the_race_reads_zero(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    card = account.scorecard({})
    assert card["race_start_date"] is None
    assert card["real"] == {"value": 0.0, "return_pct": 0.0}


def test_api_scorecard_starts_the_race_and_counts_days(tmp_path) -> None:
    def hold(messages, timeout):
        return '{"note": "Holding.", "decisions": []}'

    api = make_api(tmp_path, hold)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    status, card = call(api, "GET", "/api/v1/paper/scorecard")
    assert status == 200
    assert card["race_start_date"] == "2026-12-14"
    assert card["window_days"] == 60 and card["trading_days"] == 0
    assert card["real"]["value"] == 100.0 and card["real"]["return_pct"] == 0.0
    assert card["shadow"]["value"] == 100.0  # the deposit was mirrored in
    assert card["spy_hold"]["value"] == 100.0  # 0.2 shares at the fake 500
    call(api, "POST", "/api/v1/paper/act")
    status, card = call(api, "GET", "/api/v1/paper/scorecard")
    assert card["trading_days"] == 1
    # The shadow bought SPY during the act session; at the same fake price
    # its line is still worth the same $100.
    assert card["shadow"]["value"] == 100.0


def test_scorecard_cli(tmp_path, monkeypatch, capsys) -> None:
    import json

    from trader.cli import main

    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    monkeypatch.setattr("trader.paper.get_quotes", lambda tickers: {"SPY": 500.0})
    assert main(["paper", "--state", str(tmp_path / "paper.json"), "scorecard"]) == 0
    card = json.loads(capsys.readouterr().out)
    assert card["race_start_date"] is not None
    assert card["real"]["value"] == 100.0


# -------------------------------------------------------------- earnings veto


def test_earnings_veto_keeps_the_name_out_and_records_it(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    spy = make_signal("SPY", 500.0, 495.0, rank=1)
    spy["earnings_today"] = True
    nvda = make_signal("NVDA", 200.0, 190.0, rank=2)
    out = session(
        account,
        FakeHermes(reply(buy("SPY", 50), buy("NVDA", 50))),
        signals={"SPY": spy, "NVDA": nvda},
    )
    assert [t["ticker"] for t in out["executed"]] == ["NVDA"]
    assert "not a qualified candidate" in out["note"]  # SPY was rejected as such
    record = account.state()["last_session"]
    assert record["qualified"] == ["NVDA"]
    assert record["vetoed"] == ["SPY"]
