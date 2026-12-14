"""Playbook v4: the experiment lab — profiles, challenger books, scorecard v2.

The champion is Playbook v3's parameter set, unchanged; four challengers
(tight, loose, runner, fast) run mechanical sessions in their own books
under their own gates. Same fakes as the v2/v3 session tests.
"""

from __future__ import annotations

import json

import pytest

from tests.test_paper import call, make_api
from tests.test_session import (
    NOW,
    FakeHermes,
    at,
    make_signal,
    quotes_at,
    reply,
    session,
    signals_from,
)
from trader import signals as sig
from trader.paper import PaperAccount
from trader.profiles import CHALLENGERS, CHAMPION, FAST, LOOSE, RUNNER, TIGHT
from trader.session import guardian_check

# ------------------------------------------------------------- the profiles


def test_champion_is_exactly_the_v3_numbers() -> None:
    assert CHAMPION.band_days == 14
    assert CHAMPION.rvol_min == 1.0
    assert CHAMPION.rs_top_n == 3
    assert CHAMPION.risk_pct == 0.01
    assert CHAMPION.target_r == 2.0
    assert CHAMPION.time_stop_min == 90
    assert CHAMPION.entry_start.hour == 10 and CHAMPION.entry_start.minute == 0
    assert CHAMPION.trailing is False


def test_each_challenger_changes_only_its_own_idea() -> None:
    assert (TIGHT.rvol_min, TIGHT.rs_top_n) == (1.5, 1)
    assert (LOOSE.band_days, LOOSE.rvol_min, LOOSE.rs_top_n) == (7, 0.8, 5)
    assert RUNNER.trailing is True
    assert FAST.time_stop_min == 60
    assert (FAST.entry_start.hour, FAST.entry_start.minute) == (9, 45)
    assert set(CHALLENGERS) == {"tight", "loose", "runner", "fast"}


# ------------------------------------------------------- per-profile gates


def gate_signal(**overrides):  # type: ignore[no-untyped-def]
    signal = {
        "ticker": "XYZ",
        "price": 101.0,
        "day_open": 100.0,
        "vwap": 100.4,
        "volume_today": 10_000.0,
        "ret_from_open": 0.01,
        "rs": 0.005,
        "rs_rank": 1,
        "rvol": 1.2,
        "band_pct": 0.005,
        "band_pct_7": 0.005,
        "earnings_today": False,
    }
    signal.update(overrides)
    return signal


def gate(signal, profile, now=NOW):  # type: ignore[no-untyped-def]
    return [c["ticker"] for c in sig.qualified_candidates({"XYZ": signal}, now, profile)]


def test_tight_rejects_volume_the_champion_accepts() -> None:
    signal = gate_signal(rvol=1.2)  # fine for the champion, thin for tight
    assert gate(signal, CHAMPION) == ["XYZ"]
    assert gate(signal, TIGHT) == []


def test_tight_rejects_a_second_ranked_name() -> None:
    signal = gate_signal(rs_rank=2, rvol=1.6)  # real volume, but not the leader
    assert gate(signal, CHAMPION) == ["XYZ"]
    assert gate(signal, TIGHT) == []


def test_loose_admits_what_the_champion_rejects() -> None:
    # Rank 4 on soft volume, inside the 14-day band but clear of the 7-day
    # one: three separate champion vetoes, none of them loose's.
    signal = gate_signal(rs_rank=4, rvol=0.9, band_pct=0.02, band_pct_7=0.005)
    assert gate(signal, CHAMPION) == []
    assert gate(signal, LOOSE) == ["XYZ"]


def test_fast_opens_the_entry_window_at_945() -> None:
    signal = gate_signal()
    early = at(9, 50)
    assert gate(signal, CHAMPION, early) == []
    assert gate(signal, FAST, early) == ["XYZ"]


# ------------------------------------------------------- the trailing stop


def runner_book(tmp_path) -> PaperAccount:
    account = PaperAccount(tmp_path / "paper.json")
    book = account.variant_book("runner")
    book.deposit(100)
    # Entry 500, stop at the 495 VWAP, R = 5 a share; entered just now.
    book.buy(
        "SPY",
        25,
        500,
        "test setup",
        stop_price=495,
        entry_at=NOW.isoformat(),
    )
    return book


def sweep(book: PaperAccount, price: float, profile=RUNNER):  # type: ignore[no-untyped-def]
    return guardian_check(
        book,
        quotes_fn=quotes_at({"SPY": price}),
        signals_fn=signals_from({"SPY": make_signal("SPY", price, price - 1, rvol=0.5)}),
        now=NOW,
        profile=profile,
    )


def test_trailing_stop_ratchets_to_breakeven_at_plus_1r(tmp_path) -> None:
    book = runner_book(tmp_path)
    assert sweep(book, 506.0) == []  # +1.2R: no exit, but the stop moved
    assert book.positions_detail()["SPY"]["stop_price"] == 500.0


def test_trailing_stop_ratchets_to_plus_1r_at_plus_2r(tmp_path) -> None:
    book = runner_book(tmp_path)
    assert sweep(book, 511.0) == []  # +2.2R: still no exit — winners run
    assert book.positions_detail()["SPY"]["stop_price"] == 505.0


def test_trailing_stop_never_moves_down(tmp_path) -> None:
    book = runner_book(tmp_path)
    sweep(book, 511.0)  # stop ratchets to 505
    assert sweep(book, 508.0) == []  # between +1R and +2R: no new ratchet
    assert book.positions_detail()["SPY"]["stop_price"] == 505.0


def test_trailed_stop_is_the_exit_when_price_falls_back(tmp_path) -> None:
    book = runner_book(tmp_path)
    sweep(book, 511.0)  # stop now 505
    (trade,) = sweep(book, 504.0)  # back through the trailed stop
    assert trade["action"] == "sell"
    assert book.state()["positions"] == {}
    assert book.state()["risk"]["stopped_out"] == ["SPY"]


def test_champion_takes_its_fixed_target_where_the_runner_rides(tmp_path) -> None:
    book = runner_book(tmp_path)
    (trade,) = sweep(book, 511.0, profile=CHAMPION)  # +2.2R is the target
    assert trade["reason"] == "Sold by the system's profit target"
    assert book.state()["positions"] == {}


def test_fast_time_stop_fires_at_sixty_minutes_not_ninety(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    book = account.variant_book("fast")
    book.deposit(100)
    entered = at(9, 25)  # 65 minutes before the 10:30 sweep
    book.buy("SPY", 25, 500, "test setup", stop_price=495, entry_at=entered.isoformat())
    signals = signals_from({"SPY": make_signal("SPY", 502.0, 498.0, rvol=0.5)})
    # The champion's 90 minutes have not passed: it leaves the trade alone.
    assert (
        guardian_check(
            book, quotes_fn=quotes_at({"SPY": 502.0}), signals_fn=signals, now=NOW, profile=CHAMPION
        )
        == []
    )
    (trade,) = guardian_check(
        book, quotes_fn=quotes_at({"SPY": 502.0}), signals_fn=signals, now=NOW, profile=FAST
    )
    assert trade["reason"] == "Sold by the system's 60-minute time stop"


# ------------------------------------------- challengers trade their own books


def two_names() -> dict[str, dict]:
    """SPY leads on rank, NVDA on volume — the profiles split on them."""
    spy = make_signal("SPY", 500.0, 495.0, rank=1, rvol=1.2)
    spy["band_pct_7"] = spy["band_pct"]
    nvda = make_signal("NVDA", 200.0, 190.0, rank=2, rvol=1.6)
    nvda["band_pct_7"] = nvda["band_pct"]
    return {"SPY": spy, "NVDA": nvda}


def test_challengers_trade_independently_of_the_real_book(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = session(account, FakeHermes(reply()), signals=two_names())
    assert out["executed"] == []  # Hermes passed; the real book did nothing
    assert account.state()["positions"] == {}
    assert account.state()["cash"] == 100.0
    assert account.state()["trades"] == []

    # The champion shadow took the top candidate, as in v3.
    assert "SPY" in account.shadow().state()["positions"]
    # Tight qualifies nothing: SPY's volume is too thin, NVDA is not top-1.
    tight = account.variant_book("tight")
    assert tight.state()["positions"] == {}
    assert tight.state()["cash"] == 100.0  # seeded flat, untouched
    # Loose and runner took the same top candidate the champion did.
    for name in ("loose", "runner", "fast"):
        book = account.variant_book(name)
        assert "SPY" in book.state()["positions"], name
        assert book.state()["positions"]["SPY"]["shares"] == 0.05, name


def test_fast_enters_at_950_while_the_champion_waits(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    spy = make_signal("SPY", 500.0, 495.0, rank=1, rvol=1.2)
    spy["band_pct_7"] = spy["band_pct"]
    session(account, FakeHermes(reply()), signals={"SPY": spy}, now=at(9, 50))
    assert account.shadow().state()["positions"] == {}  # the champion waits for 10:00
    assert "SPY" in account.variant_book("fast").state()["positions"]
    assert account.variant_book("runner").state()["positions"] == {}


def test_deposits_are_mirrored_into_every_lab_book(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    session(account, FakeHermes(reply()), signals=two_names())
    account.deposit(50)
    account.mirror_deposit(50.0, 500.0)
    # Tight never traded: 100 seeded + 50 mirrored.
    assert account.variant_book("tight").state()["cash"] == 150.0
    # Loose bought $25 of SPY: 75 left + 50 mirrored.
    assert account.variant_book("loose").state()["cash"] == 125.0
    race = account.race_state()
    assert race is not None
    for name in ("tight", "loose", "runner", "fast"):
        assert race["variants"][name]["base"] == 150.0
        assert race["variants"][name]["started_date"] == "2026-12-14"


def test_variants_seed_once_and_never_before_the_race(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    assert account.ensure_variants(100.0, NOW) == []  # no race yet
    assert account.race_state() is None
    account.ensure_race(100.0, 500.0, NOW)
    assert account.ensure_variants(100.0, NOW) == ["tight", "loose", "runner", "fast"]
    assert account.ensure_variants(100.0, NOW) == []  # and only once


# ---------------------------------------------------------- scorecard v2


def seeded(tmp_path) -> PaperAccount:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.ensure_race(100.0, 500.0, NOW)
    account.ensure_variants(100.0, NOW)
    return account


def test_scorecard_variants_start_flat_and_unproven(tmp_path) -> None:
    account = seeded(tmp_path)
    card = account.scorecard({"SPY": 500.0})
    assert [v["name"] for v in card["variants"]] == [
        "champion",
        "tight",
        "loose",
        "runner",
        "fast",
    ]
    for entry in card["variants"]:
        assert entry["value"] == 100.0
        assert entry["return_pct"] == 0.0
        assert entry["trades"] == 0
        assert entry["win_rate"] is None  # nothing has closed yet
        assert entry["max_drawdown_pct"] == 0.0
        assert entry["eligible"] is False
    by_name = {v["name"]: v for v in card["variants"]}
    assert by_name["champion"]["started_date"] == "2026-12-14"
    assert by_name["tight"]["started_date"] == "2026-12-14"
    # The v3 lines are untouched by the new key.
    assert card["real"] == {"value": 100.0, "return_pct": 0.0}
    assert card["shadow"] == {"value": 100.0, "return_pct": 0.0}


def test_scorecard_counts_win_rate_and_drawdown_from_the_book(tmp_path) -> None:
    account = seeded(tmp_path)
    book = account.variant_book("tight")
    book.buy("SPY", 25, 500, "setup")
    book.snapshot({"SPY": 500.0})  # value 100
    book.snapshot({"SPY": 400.0})  # value 95: the trough
    book.snapshot({"SPY": 500.0})  # value 100 again
    book.sell("SPY", "all", 600, "winner")  # +$5 closed
    book.snapshot({"SPY": 600.0})  # value 105: the peak
    book.buy("SPY", 25, 500, "setup")
    book.snapshot({"SPY": 400.0})  # value 100
    book.sell("SPY", "all", 400, "loser")  # -$5 closed
    card = account.scorecard({"SPY": 500.0})
    (tight,) = [v for v in card["variants"] if v["name"] == "tight"]
    assert tight["trades"] == 4  # two buys, two sells
    assert tight["win_rate"] == 0.5  # one winner, one loser
    # Deepest fall from a running peak: 100 -> 95 (5%) beats 105 -> 100.
    assert tight["max_drawdown_pct"] == pytest.approx(0.05)
    assert tight["value"] == 100.0
    assert tight["return_pct"] == 0.0


def _set_race_days(account: PaperAccount, days: int) -> None:
    state = json.loads(account.path.read_text())
    state["race"]["session_days"] = [f"2026-11-{d:02d}" for d in range(1, days + 1)]
    account.path.write_text(json.dumps(state))


def test_eligibility_needs_twenty_days_a_win_and_no_worse_drawdown(tmp_path) -> None:
    account = seeded(tmp_path)
    tight = account.variant_book("tight")
    tight.buy("SPY", 25, 500, "setup")
    tight.snapshot({"SPY": 600.0})  # worth 105: +5% on the champion's 0%

    def eligible() -> bool:
        card = account.scorecard({"SPY": 600.0})
        return {v["name"]: v for v in card["variants"]}["tight"]["eligible"]

    _set_race_days(account, 19)
    assert eligible() is False  # too young, however good it looks
    _set_race_days(account, 20)
    assert eligible() is True  # old enough, ahead, drawdown no worse (0 <= 0)

    # A dip the champion never took disqualifies it, even recovered.
    tight.snapshot({"SPY": 400.0})  # value 95: a 9.5% peak-to-trough fall
    tight.snapshot({"SPY": 600.0})  # recovered to 105, still +5%
    assert eligible() is False


def test_eligibility_needs_to_beat_the_champion_not_just_survive(tmp_path) -> None:
    account = seeded(tmp_path)
    _set_race_days(account, 25)
    card = account.scorecard({"SPY": 500.0})
    by_name = {v["name"]: v for v in card["variants"]}
    # Everybody is flat at 0%: nobody is *beating* the champion.
    assert all(v["eligible"] is False for v in card["variants"])
    assert by_name["champion"]["eligible"] is False  # the bar itself, always


def test_api_scorecard_carries_the_variants(tmp_path) -> None:
    def hold(messages, timeout):
        return '{"note": "Holding.", "decisions": []}'

    api = make_api(tmp_path, hold)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    status, card = call(api, "GET", "/api/v1/paper/scorecard")
    assert status == 200
    assert [v["name"] for v in card["variants"]] == [
        "champion",
        "tight",
        "loose",
        "runner",
        "fast",
        "crypto",  # Playbook v6: the scorecard endpoint seeds the crypto book
    ]
    assert card["real"] == {"value": 100.0, "return_pct": 0.0}  # v3 shape intact
