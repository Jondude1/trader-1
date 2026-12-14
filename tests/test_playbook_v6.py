"""Playbook v6: the crypto challenger — split stake, tiered costs, tight alts.

The market is faked with canned quotes and canned signal snapshots (and,
for the signal builder itself, synthetic 30-minute bars), so every path
is deterministic. Sessions run at 10:30 ET on a Monday unless a test
says otherwise — the crypto book does not care, which is rather the
point.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from trader.paper import PaperAccount, fill_price
from trader.session import (
    ALT_STOP_REASON,
    ALT_TRAIL_REASON,
    DAILY_LOSS_REASON,
    TARGET_REASON,
    _crypto_fill,
    crypto_guardian_check,
    crypto_slippage_bps,
    crypto_tick_at,
    next_crypto_tick_after,
    next_session_after,
    next_wake,
    run_crypto_session,
    run_shadow_session,
)
from trader.signals import (
    CRYPTO_MAJORS,
    CRYPTO_UNIVERSE,
    BandCache,
    build_crypto_signals,
    crypto_qualified_candidates,
)

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 10, 30, tzinfo=ET)  # a Monday


def quotes_at(prices):
    def fn(tickers):
        return {
            t: {"price": prices[t], "previous_close": prices[t]} for t in tickers if t in prices
        }

    return fn


def make_crypto_signal(ticker, price, vwap, *, rank=1, rs=0.01, rvol=1.5, band=0.001):
    day_open = 98.0  # every canned price sits above its day open and band
    return {
        "ticker": ticker,
        "price": float(price),
        "day_open": day_open,
        "vwap": float(vwap),
        "volume_today": 1_000_000.0,
        "ret_from_open": price / day_open - 1.0,
        "rs": rs,
        "rs_rank": rank,
        "rvol": rvol,
        "band_pct": band,
    }


def signals_from(mapping):
    def fn(tickers, now):
        return {t: mapping[t] for t in tickers if t in mapping}

    return fn


def seeded(tmp_path, stake=150.0) -> PaperAccount:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)  # deposits only exist as $50/$100, by Jon's design
    account.deposit(50)
    account.ensure_race(stake, 500.0, NOW)
    account.ensure_variants(stake, NOW)
    return account


def crypto_position(
    book, ticker, *, price=100.0, stop=94.0, entry_vwap=None, amount=25.0, entry_at=None
):
    """Open a position directly, the way a filled session buy would leave it."""
    return book.buy(
        ticker,
        amount,
        price,
        "test setup",
        stop_price=stop,
        entry_vwap=entry_vwap,
        entry_at=(entry_at or NOW).isoformat(timespec="seconds"),
    )


# ------------------------------------------------------------- the universe


def test_universe_is_two_majors_and_six_alts() -> None:
    assert CRYPTO_UNIVERSE == [
        "BTC-USD",
        "ETH-USD",
        "SOL-USD",
        "XRP-USD",
        "DOGE-USD",
        "ADA-USD",
        "AVAX-USD",
        "LINK-USD",
    ]
    assert set(CRYPTO_MAJORS) == {"BTC-USD", "ETH-USD"}
    assert CRYPTO_MAJORS[0] == "BTC-USD"  # the relative-strength anchor


# ------------------------------------------------- the split stake ($75)


def test_crypto_seed_is_75_exactly_once_and_deposits_are_halved(tmp_path) -> None:
    account = seeded(tmp_path)
    assert account.ensure_crypto(NOW) is True
    assert account.ensure_crypto(NOW) is False  # seeded once, never re-seeded
    book = account.crypto_book()
    assert book.state()["cash"] == 75.0
    assert book.state()["deposits_total"] == 75.0

    account.mirror_deposit(50.0, 500.0)
    # The crypto book takes half the deposit; every other book takes it all.
    assert book.state()["cash"] == 100.0
    assert book.state()["deposits_total"] == 100.0
    assert account.shadow().state()["cash"] == 200.0
    assert account.variant_book("tight").state()["cash"] == 200.0
    race = account.race_state()
    assert race is not None
    assert race["variants"]["crypto"]["base"] == 100.0  # 75 + half of 50
    assert race["variants"]["crypto"]["mirror_fraction"] == 0.5
    assert race["variants"]["tight"]["base"] == 200.0  # 150 + the full 50


def test_crypto_seed_waits_for_the_race(tmp_path) -> None:
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    assert account.ensure_crypto(NOW) is False  # no race, no book
    assert account.crypto_book().state()["cash"] == 0.0


def test_scorecard_appends_crypto_with_its_own_base(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    card = account.scorecard({"SPY": 500.0})
    assert [v["name"] for v in card["variants"]] == [
        "champion",
        "tight",
        "loose",
        "runner",
        "fast",
        "crypto",
    ]
    crypto = card["variants"][-1]
    assert crypto["value"] == 75.0
    assert crypto["return_pct"] == 0.0
    assert crypto["started_date"] == "2026-12-14"
    assert crypto["eligible"] is False

    account.mirror_deposit(50.0, 500.0)
    crypto = account.scorecard({"SPY": 500.0})["variants"][-1]
    assert crypto["value"] == 100.0  # the halved deposit arrived...
    assert crypto["return_pct"] == 0.0  # ...and the base grew with it


# ------------------------------------------------------------ fill tiers


def test_per_tier_slippage() -> None:
    assert crypto_slippage_bps("BTC-USD") == 50.0
    assert crypto_slippage_bps("ETH-USD") == 50.0
    assert crypto_slippage_bps("SOL-USD") == 150.0
    assert crypto_slippage_bps("LINK-USD") == 150.0
    assert _crypto_fill("buy", "BTC-USD", 100.0) == pytest.approx(100.5)
    assert _crypto_fill("sell", "ETH-USD", 100.0) == pytest.approx(99.5)
    assert _crypto_fill("buy", "SOL-USD", 100.0) == pytest.approx(101.5)
    assert _crypto_fill("sell", "DOGE-USD", 100.0) == pytest.approx(98.5)
    # Equities stay at the flat 5bp, untouched by the crypto tiers.
    assert fill_price("buy", 100.0) == pytest.approx(100.05)
    assert fill_price("sell", 100.0) == pytest.approx(99.95)


# --------------------------------------------------------- the tight alts


def test_alt_trailing_stop_ratchets_and_fires_at_minus_four_from_peak(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    book = account.crypto_book()
    crypto_position(book, "SOL-USD")  # in at 100, hard stop 94
    book.snapshot({"SOL-USD": 100.0})  # fixes the day's start value at $75

    def sweep(price, minutes):
        return crypto_guardian_check(
            book,
            quotes_fn=quotes_at({"SOL-USD": price}),
            signals_fn=signals_from({}),
            now=NOW + timedelta(minutes=minutes),
        )

    # The run to 110 earns nothing but a higher peak, persisted in the book.
    assert sweep(110.0, 5) == []
    assert book.positions_detail()["SOL-USD"]["peak_price"] == 110.0
    # -3.9% from the peak is still inside the leash.
    assert sweep(105.71, 10) == []
    assert "SOL-USD" in book.state()["positions"]
    # -4.0% from the peak: the trailing slide stop sells, at alt cost.
    (trade,) = sweep(105.6, 15)
    assert trade["reason"] == ALT_TRAIL_REASON
    assert trade["price"] == pytest.approx(105.6 * 0.985)
    assert book.state()["positions"] == {}
    assert "SOL-USD" in book.state()["risk"]["stopped_out"]


def test_alt_hard_stop_fires_at_minus_six_percent(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    book = account.crypto_book()
    crypto_position(book, "SOL-USD")
    book.snapshot({"SOL-USD": 100.0})
    (trade,) = crypto_guardian_check(
        book,
        quotes_fn=quotes_at({"SOL-USD": 94.0}),  # straight to entry x 0.94
        signals_fn=signals_from({}),
        now=NOW + timedelta(minutes=5),
    )
    assert trade["reason"] == ALT_STOP_REASON
    assert trade["price"] == pytest.approx(94.0 * 0.985)
    assert book.state()["positions"] == {}


def test_alt_at_minus_five_is_the_trailing_stop_not_the_hard_stop(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    book = account.crypto_book()
    crypto_position(book, "SOL-USD")
    book.snapshot({"SOL-USD": 100.0})
    (trade,) = crypto_guardian_check(
        book,
        quotes_fn=quotes_at({"SOL-USD": 95.0}),  # above the hard stop, past -4% off peak
        signals_fn=signals_from({}),
        now=NOW + timedelta(minutes=5),
    )
    assert trade["reason"] == ALT_TRAIL_REASON


def test_majors_use_champion_exits_and_never_ratchet_a_peak(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    book = account.crypto_book()
    crypto_position(book, "BTC-USD", stop=95.0, entry_vwap=95.0)
    book.snapshot({"BTC-USD": 100.0})

    def sweep(price, minutes):
        return crypto_guardian_check(
            book,
            quotes_fn=quotes_at({"BTC-USD": price}),
            signals_fn=signals_from({"BTC-USD": make_crypto_signal("BTC-USD", price, 90.0)}),
            now=NOW + timedelta(minutes=minutes),
        )

    # +5% earns no exit and — unlike an alt — records no peak.
    assert sweep(105.0, 5) == []
    assert book.positions_detail()["BTC-USD"].get("peak_price") is None
    # The champion +2R target (entry 100, risk 5) sells at 110, at major cost.
    (trade,) = sweep(110.0, 10)
    assert trade["reason"] == TARGET_REASON
    assert trade["price"] == pytest.approx(110.0 * 0.995)


# ------------------------------------------------------- RS versus Bitcoin


def test_rs_vs_btc_qualification() -> None:
    signals = {
        # BTC is up 2% on its day and passes its own gates: it qualifies
        # on the anchor rule even though its rs is exactly 0.
        "BTC-USD": make_crypto_signal("BTC-USD", 102.0, 101.0, rank=2, rs=0.0),
        # SOL is beating Bitcoin: qualifies.
        "SOL-USD": make_crypto_signal("SOL-USD", 105.0, 103.0, rank=1, rs=0.03),
        # XRP is up in absolute terms but lagging Bitcoin: it does not
        # qualify, even though every other gate passes.
        "XRP-USD": make_crypto_signal("XRP-USD", 101.0, 100.5, rank=3, rs=-0.01),
    }
    qualified = crypto_qualified_candidates(signals)
    assert [c["ticker"] for c in qualified] == ["SOL-USD", "BTC-USD"]


def _day_frame(day: date, closes: list[float], volumes: list[float]) -> pd.DataFrame:
    idx = pd.date_range(
        datetime(day.year, day.month, day.day, tzinfo=ET), periods=len(closes), freq="30min"
    )
    opens = [100.0, *closes[1:]]
    return pd.DataFrame(
        {"open": opens, "high": closes, "low": closes, "close": closes, "volume": volumes},
        index=idx,
    )


def test_build_crypto_signals_from_bars(tmp_path) -> None:
    # Two prior days, flat at 100.5 off a 100 open: a 0.5% band at every
    # slot, and 22,000 cumulative volume by the 10:30 slot.
    history = pd.concat(
        [
            _day_frame(date(2026, 12, 12), [100.5] * 48, [1000.0] * 48),
            _day_frame(date(2026, 12, 13), [100.5] * 48, [1000.0] * 48),
        ]
    )

    def ramp(final: float) -> list[float]:
        return [100.0 + (final - 100.0) * i / 21 for i in range(22)]

    today = {
        "BTC-USD": _day_frame(date(2026, 12, 14), ramp(102.0), [2000.0] * 22),
        "SOL-USD": _day_frame(date(2026, 12, 14), ramp(103.0), [2000.0] * 22),
        "XRP-USD": _day_frame(date(2026, 12, 14), ramp(101.0), [2000.0] * 22),
    }
    signals = build_crypto_signals(
        ["BTC-USD", "SOL-USD", "XRP-USD"],
        NOW,
        today_fn=lambda t: today[t],
        history_fn=lambda t: history,
        cache=BandCache(tmp_path / "bands.json"),
    )
    assert signals["SOL-USD"]["rs"] == pytest.approx(0.01)
    assert signals["SOL-USD"]["rs_rank"] == 1
    assert signals["BTC-USD"]["rs"] == pytest.approx(0.0)
    assert signals["XRP-USD"]["rs"] == pytest.approx(-0.01)
    # Double the usual cumulative volume at this slot, for every coin.
    assert signals["BTC-USD"]["rvol"] == pytest.approx(2.0)
    qualified = crypto_qualified_candidates(signals)
    assert [c["ticker"] for c in qualified] == ["SOL-USD", "BTC-USD"]


# ------------------------------------------------------------ the session


def test_crypto_session_buys_the_top_candidate_at_alt_cost(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    book = account.crypto_book()
    signals = {
        "SOL-USD": make_crypto_signal("SOL-USD", 100.0, 98.0, rank=1, rs=0.03),
        "BTC-USD": make_crypto_signal("BTC-USD", 100.0, 98.0, rank=2, rs=0.0, rvol=0.5),
    }
    prices = {t: 100.0 for t in CRYPTO_UNIVERSE}
    result = run_crypto_session(
        account,
        quotes_fn=quotes_at(prices),
        signals_fn=signals_from(signals),
        now=NOW,
    )
    (trade,) = result["trades"]
    assert trade["ticker"] == "SOL-USD"
    assert trade["price"] == pytest.approx(101.5)  # the 150bp alt fill
    pos = book.state()["positions"]["SOL-USD"]
    assert pos["entry_price"] == pytest.approx(101.5)
    # Sized against the tight hard stop: entry x 0.94, not the VWAP.
    assert pos["stop_price"] == pytest.approx(101.5 * 0.94)
    assert book.state()["last_session"]["note"].startswith("Crypto: bought SOL-USD")


def test_crypto_breaker_flattens_only_the_crypto_book(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    account.buy(
        "SPY",
        50.0,
        500.0,
        "test setup",
        stop_price=495.0,
        entry_vwap=495.0,
        entry_at=NOW.isoformat(timespec="seconds"),
    )
    book = account.crypto_book()
    crypto_position(book, "SOL-USD")
    book.snapshot({"SOL-USD": 100.0})  # the crypto day starts at $75
    # The book is down 3.3% on its day: its own breaker flattens it.
    (trade,) = crypto_guardian_check(
        book,
        quotes_fn=quotes_at({"SOL-USD": 90.0}),
        signals_fn=signals_from({}),
        now=NOW + timedelta(minutes=5),
    )
    assert trade["reason"] == DAILY_LOSS_REASON
    assert trade["price"] == pytest.approx(90.0 * 0.985)
    assert book.state()["positions"] == {}
    # The real book's position is not the crypto book's business.
    assert account.held_tickers() == ["SPY"]


def test_no_flatten_for_crypto_at_1555(tmp_path) -> None:
    account = seeded(tmp_path)
    account.ensure_crypto(NOW)
    shadow = account.shadow()
    shadow.buy(
        "SPY",
        50.0,
        500.0,
        "test setup",
        stop_price=495.0,
        entry_vwap=495.0,
        entry_at=NOW.isoformat(timespec="seconds"),
    )
    book = account.crypto_book()
    close = datetime(2026, 12, 14, 15, 56, tzinfo=ET)
    crypto_position(book, "SOL-USD", entry_at=close)  # fresh: no time stop due

    run_shadow_session(
        account,
        quotes_fn=quotes_at({"SPY": 500.0}),
        signals_fn=signals_from({}),
        now=close,
    )
    assert shadow.state()["positions"] == {}  # the equity book flattened

    result = run_crypto_session(
        account,
        quotes_fn=quotes_at({"SOL-USD": 100.0}),
        signals_fn=signals_from({}),
        now=close,
    )
    assert result["trades"] == []
    assert "SOL-USD" in book.state()["positions"]  # the crypto book holds on


# ---------------------------------------------------------- loop schedule


def test_next_wake_at_night_is_the_crypto_cadence(tmp_path) -> None:
    account = seeded(tmp_path)
    night = datetime(2026, 12, 15, 3, 0, tzinfo=ET)  # Tuesday, 03:00
    # The equity cadence sleeps until the open; the crypto tick is 03:30.
    assert next_session_after(night) == datetime(2026, 12, 15, 9, 30, tzinfo=ET)
    assert crypto_tick_at(night) == night
    assert next_crypto_tick_after(night) == datetime(2026, 12, 15, 3, 30, tzinfo=ET)
    assert next_wake(account, night) == datetime(2026, 12, 15, 3, 30, tzinfo=ET)
    # With a crypto position open, the guardian tightens the wake to 03:05.
    account.ensure_crypto(NOW)
    crypto_position(account.crypto_book(), "BTC-USD", stop=95.0, entry_vwap=95.0)
    assert next_wake(account, night) == datetime(2026, 12, 15, 3, 5, tzinfo=ET)


def test_next_wake_in_market_hours_aligns_both_cadences(tmp_path) -> None:
    account = seeded(tmp_path)
    at = datetime(2026, 12, 14, 11, 0, tzinfo=ET)  # Monday, on the hour
    # Session slot and crypto tick land together at 11:30.
    assert next_wake(account, at) == datetime(2026, 12, 14, 11, 30, tzinfo=ET)
