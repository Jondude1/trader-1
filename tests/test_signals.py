"""Playbook v2 signal math: VWAP, noise bands, RS ranking, RVOL, gates.

Everything here runs on synthetic bars — no network, no yfinance download.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from trader import signals as sig

ET = ZoneInfo("America/New_York")
MON = date(2026, 12, 14)  # a Monday
TUE = date(2026, 12, 15)
NOW = datetime(2026, 12, 14, 10, 30, tzinfo=ET)


def frame(rows: list[tuple[datetime, float, float, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": [r[1] for r in rows],
            "high": [r[2] for r in rows],
            "low": [r[3] for r in rows],
            "close": [r[4] for r in rows],
            "volume": [r[5] for r in rows],
        },
        index=pd.DatetimeIndex([r[0] for r in rows]),
    )


def at(day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=ET)


def today_bars(day: date, day_open: float, end: float, volume: float) -> pd.DataFrame:
    """5m bars 9:30-10:30 walking linearly from day_open to end."""
    rows = []
    steps = 12
    for i in range(steps + 1):
        stamp = at(day, 9, 30) + timedelta(minutes=5 * i)
        price = day_open + (end - day_open) * i / steps
        rows.append((stamp, price, price, price, price, volume))
    return frame(rows)


def history_30m(days_prices: list[tuple[date, float, float]]) -> pd.DataFrame:
    """30m bars at 9:30, 10:00 and 10:30; day open and the slot close given."""
    rows = []
    for day, day_open, slot_close in days_prices:
        rows.append((at(day, 9, 30), day_open, day_open, day_open, day_open, 400.0))
        rows.append((at(day, 10, 0), day_open, slot_close, slot_close, slot_close, 600.0))
        rows.append((at(day, 10, 30), day_open, slot_close, slot_close, slot_close, 0.0))
    return frame(rows)


# --------------------------------------------------------------------- VWAP


def test_vwap_uses_typical_price_times_volume() -> None:
    bars = frame(
        [
            (at(MON, 9, 30), 100.0, 102.0, 98.0, 100.0, 10.0),  # typical 100
            (at(MON, 9, 35), 110.0, 112.0, 108.0, 110.0, 30.0),  # typical 110
        ]
    )
    assert sig.compute_vwap(bars) == pytest.approx((100 * 10 + 110 * 30) / 40)


def test_vwap_degrades_to_none() -> None:
    assert sig.compute_vwap(frame([])) is None
    zero_volume = frame([(at(MON, 9, 30), 100.0, 100.0, 100.0, 100.0, 0.0)])
    assert sig.compute_vwap(zero_volume) is None


# -------------------------------------------------------------- noise bands


def test_noise_band_is_the_mean_absolute_move_per_slot() -> None:
    history = history_30m(
        [
            (date(2026, 11, 30), 100.0, 101.0),  # +1%
            (date(2026, 12, 1), 100.0, 102.0),  # +2%
            (date(2026, 12, 2), 200.0, 194.0),  # -3%
        ]
    )
    bands = sig.compute_noise_bands(history)
    assert bands[(10, 0)] == pytest.approx(0.02)
    assert bands[(9, 30)] == pytest.approx(0.0)


def test_noise_band_excludes_today() -> None:
    history = history_30m(
        [
            (date(2026, 12, 11), 100.0, 101.0),
            (MON, 100.0, 150.0),  # today's wild move must not widen its own band
        ]
    )
    bands = sig.compute_noise_bands(history, exclude=MON)
    assert bands[(10, 0)] == pytest.approx(0.01)


def test_avg_daily_volume_averages_whole_days() -> None:
    history = history_30m(
        [
            (date(2026, 12, 11), 100.0, 101.0),  # 1000 shares
            (date(2026, 12, 10), 100.0, 101.0),  # 1000 shares
        ]
    )
    assert sig.avg_daily_volume(history) == pytest.approx(1000.0)


def test_band_cache_recomputes_once_per_ticker_per_day(tmp_path) -> None:
    cache = sig.BandCache(tmp_path / "cache.json")
    calls = 0

    def history_fn(ticker: str) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        return history_30m([(date(2026, 12, 11), 100.0, 101.0)])

    first = cache.get("NVDA", MON, history_fn)
    second = cache.get("NVDA", MON, history_fn)
    assert first == second
    assert calls == 1
    assert first["bands"]["10:00"] == pytest.approx(0.01)
    assert first["avg_daily_volume"] == pytest.approx(1000.0)

    cache.get("NVDA", TUE, history_fn)  # a new day recomputes
    assert calls == 2
    stored = json.loads((tmp_path / "cache.json").read_text())
    assert set(stored) == {"NVDA"}


def test_band_cache_survives_a_corrupt_file(tmp_path) -> None:
    path = tmp_path / "cache.json"
    path.write_text("not json")
    cache = sig.BandCache(path)
    entry = cache.get("NVDA", MON, lambda t: history_30m([(date(2026, 12, 11), 100.0, 101.0)]))
    assert entry["avg_daily_volume"] == pytest.approx(1000.0)


# ------------------------------------------------------------ session clock


def test_elapsed_fraction_of_the_session() -> None:
    assert sig.elapsed_fraction(datetime(2026, 12, 14, 9, 0, tzinfo=ET)) == 0.0
    assert sig.elapsed_fraction(datetime(2026, 12, 14, 9, 30, tzinfo=ET)) == 0.0
    assert sig.elapsed_fraction(datetime(2026, 12, 14, 12, 45, tzinfo=ET)) == pytest.approx(0.5)
    assert sig.elapsed_fraction(datetime(2026, 12, 14, 16, 0, tzinfo=ET)) == 1.0
    assert sig.elapsed_fraction(datetime(2026, 12, 14, 17, 0, tzinfo=ET)) == 1.0


def test_slot_for_floors_to_the_half_hour() -> None:
    assert sig.slot_for(datetime(2026, 12, 14, 10, 17, tzinfo=ET)) == (10, 0)
    assert sig.slot_for(datetime(2026, 12, 14, 10, 47, tzinfo=ET)) == (10, 30)


# ------------------------------------------------------------ build_signals


def _history(day_open: float = 100.0) -> pd.DataFrame:
    return history_30m([(date(2026, 12, 11), day_open, day_open * 1.01)])


def build(tmp_path, now: datetime = NOW) -> dict[str, dict[str, float | int | None]]:
    todays = {
        "SPY": today_bars(MON, 500.0, 505.0, 10_000.0),  # +1%
        "NVDA": today_bars(MON, 100.0, 104.0, 20_000.0),  # +4%
        "QQQ": today_bars(MON, 400.0, 396.0, 5_000.0),  # -1%
    }
    return sig.build_signals(
        ["SPY", "NVDA", "QQQ"],
        now,
        today_fn=lambda t: todays.get(t),
        history_fn=lambda t: _history(),
        earnings_fn=lambda t, d: False,
        cache=sig.BandCache(tmp_path / "cache.json"),
    )


def test_build_signals_ranks_by_relative_strength(tmp_path) -> None:
    out = build(tmp_path)
    assert out["NVDA"]["rs_rank"] == 1
    assert out["SPY"]["rs_rank"] == 2
    assert out["QQQ"]["rs_rank"] == 3
    assert out["NVDA"]["rs"] == pytest.approx(0.03)
    assert out["SPY"]["rs"] == pytest.approx(0.0)
    assert out["QQQ"]["rs"] == pytest.approx(-0.02)
    assert out["NVDA"]["price"] == pytest.approx(104.0)
    assert out["NVDA"]["day_open"] == pytest.approx(100.0)
    assert out["NVDA"]["band_pct"] == pytest.approx(0.01)


def test_build_signals_rvol_scales_by_elapsed_time(tmp_path) -> None:
    out = build(tmp_path)
    # NVDA printed 13 bars x 20,000 = 260,000 shares by 10:30; the 20-day
    # average day is 1,000 shares, and only 60/390 of the session has run.
    assert out["NVDA"]["volume_today"] == pytest.approx(260_000.0)
    assert out["NVDA"]["rvol"] == pytest.approx(260_000 / (1000 * (60 / 390)))


def test_build_signals_missing_bars_drop_the_ticker(tmp_path) -> None:
    out = sig.build_signals(
        ["SPY", "NVDA"],
        NOW,
        today_fn=lambda t: None,
        history_fn=lambda t: _history(),
        earnings_fn=lambda t, d: False,
        cache=sig.BandCache(tmp_path / "cache.json"),
    )
    assert out["SPY"]["price"] is None
    assert out["NVDA"]["price"] is None
    assert sig.qualified_candidates(out, NOW) == []


def test_normalize_lowercases_and_localizes() -> None:
    raw = pd.DataFrame(
        {"Open": [1.0], "High": [1.0], "Low": [1.0], "Close": [1.0], "Volume": [5.0]},
        index=pd.DatetimeIndex(["2026-12-14 09:30:00"]),
    )
    out = sig._normalize(raw, only_date=None)
    assert out is not None
    assert list(out.columns) == ["open", "high", "low", "close", "volume"]
    assert out.index.tz is not None
    assert sig._normalize(raw.iloc[0:0], only_date=None) is None
    assert sig._normalize(None, only_date=None) is None


# -------------------------------------------------------- qualification gate


def qualified_base(**overrides: float | int | None) -> dict[str, float | int | None]:
    signal: dict[str, float | int | None] = {
        "ticker": "XYZ",
        "price": 101.0,
        "day_open": 100.0,
        "vwap": 100.4,
        "volume_today": 10_000.0,
        "ret_from_open": 0.01,
        "rs": 0.005,
        "rs_rank": 2,
        "rvol": 1.2,
        "band_pct": 0.005,  # band threshold: 100.5
    }
    signal.update(overrides)
    return signal


def gate(signal: dict[str, float | int | None], now: datetime = NOW) -> list[str]:
    return [c["ticker"] for c in sig.qualified_candidates({"XYZ": signal}, now)]


def test_qualification_accepts_a_clean_setup() -> None:
    assert gate(qualified_base()) == ["XYZ"]


def test_qualification_veto_price_inside_the_noise_band() -> None:
    assert gate(qualified_base(price=100.4)) == []


def test_qualification_veto_price_below_vwap() -> None:
    assert gate(qualified_base(vwap=101.5)) == []


def test_qualification_veto_rank_outside_top_three() -> None:
    assert gate(qualified_base(rs_rank=4)) == []


def test_qualification_veto_rvol_below_one() -> None:
    assert gate(qualified_base(rvol=0.9)) == []


def test_qualification_veto_before_ten_am() -> None:
    assert gate(qualified_base(), datetime(2026, 12, 14, 9, 45, tzinfo=ET)) == []


def test_qualification_veto_after_the_flatten() -> None:
    assert gate(qualified_base(), datetime(2026, 12, 14, 15, 56, tzinfo=ET)) == []


def test_qualification_veto_missing_data() -> None:
    assert gate(qualified_base(band_pct=None)) == []
    assert gate(qualified_base(vwap=None)) == []
    assert gate(qualified_base(rs_rank=None)) == []


def test_qualification_veto_weekend() -> None:
    saturday = datetime(2026, 12, 19, 10, 30, tzinfo=ET)
    assert gate(qualified_base(), saturday) == []


def test_qualification_returns_candidates_in_rank_order() -> None:
    signals_in = {
        "AAA": qualified_base(rs_rank=3),
        "BBB": qualified_base(rs_rank=1),
        "CCC": qualified_base(rs_rank=2),
    }
    for ticker, signal in signals_in.items():
        signal["ticker"] = ticker
    out = sig.qualified_candidates(signals_in, NOW)
    assert [c["ticker"] for c in out] == ["BBB", "CCC", "AAA"]


# --------------------------------------------------------- earnings veto (v3)


def test_earnings_today_vetoes_an_otherwise_clean_setup() -> None:
    signal = qualified_base(earnings_today=True)
    assert gate(signal) == []
    vetoed = sig.vetoed_candidates({"XYZ": signal}, NOW)
    assert [c["ticker"] for c in vetoed] == ["XYZ"]


def test_no_earnings_means_no_veto() -> None:
    signal = qualified_base(earnings_today=False)
    assert gate(signal) == ["XYZ"]
    assert sig.vetoed_candidates({"XYZ": signal}, NOW) == []


def test_a_failing_gate_is_not_blamed_on_the_veto() -> None:
    # Weak volume already disqualifies the ticker; the veto list stays empty.
    signal = qualified_base(earnings_today=True, rvol=0.5)
    assert sig.vetoed_candidates({"XYZ": signal}, NOW) == []


def test_earnings_dates_reads_both_calendar_shapes() -> None:
    as_dict = {"Earnings Date": [date(2026, 12, 14), date(2026, 12, 21)]}
    assert sig._earnings_dates(as_dict) == [date(2026, 12, 14), date(2026, 12, 21)]
    frame = pd.DataFrame(
        {0: [[datetime(2026, 12, 14, 7, 0)]], 1: [None]},
        index=["Earnings Date"],
    )
    assert sig._earnings_dates(frame) == [date(2026, 12, 14)]
    assert sig._earnings_dates(None) == []
    assert sig._earnings_dates({"Something Else": [date(2026, 12, 14)]}) == []
    assert sig._earnings_dates({"Earnings Date": ["not a date"]}) == []


def test_earnings_cache_checks_once_per_ticker_per_day(tmp_path) -> None:
    cache = sig.BandCache(tmp_path / "cache.json")
    calls: list[str] = []

    def earnings_fn(ticker: str, day: date) -> bool:
        calls.append(ticker)
        return ticker == "NVDA"

    assert cache.earnings_today("NVDA", MON, earnings_fn) is True
    assert cache.earnings_today("NVDA", MON, earnings_fn) is True
    assert calls == ["NVDA"]  # the second read came from the cache
    assert cache.earnings_today("NVDA", TUE, earnings_fn) is True  # a new day rechecks
    assert calls == ["NVDA", "NVDA"]
    # ...and the bands sharing the file still compute and merge cleanly.
    entry = cache.get("NVDA", MON, lambda t: history_30m([(date(2026, 12, 11), 100.0, 101.0)]))
    assert entry["earnings_today"] is True
    assert entry["bands"]["10:00"] == pytest.approx(0.01)


def test_earnings_fetch_failure_fails_open(tmp_path) -> None:
    cache = sig.BandCache(tmp_path / "cache.json")

    def down(ticker: str, day: date) -> bool:
        raise OSError("no calendar")

    assert cache.earnings_today("NVDA", MON, down) is False


def test_build_signals_marks_earnings_from_the_fetch(tmp_path) -> None:
    todays = {"NVDA": today_bars(MON, 100.0, 104.0, 20_000.0)}
    out = sig.build_signals(
        ["NVDA"],
        NOW,
        today_fn=lambda t: todays.get(t),
        history_fn=lambda t: _history(),
        earnings_fn=lambda t, d: t == "NVDA",
        cache=sig.BandCache(tmp_path / "cache.json"),
    )
    assert out["NVDA"]["earnings_today"] is True
    assert sig.qualified_candidates(out, NOW) == []
    assert [c["ticker"] for c in sig.vetoed_candidates(out, NOW)] == ["NVDA"]
