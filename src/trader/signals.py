"""Deterministic intraday signals for the paper account (Playbook v2).

Everything in this module is code, not AI: today's VWAP, the Zarattini-style
noise band (how far price normally wanders from the open by this time of
day, averaged over the last 14 sessions), relative strength against SPY,
and relative volume. The session runner turns these into the qualified
candidate list — the only tickers Hermes may buy — so the entry gates hold
no matter what any language model thinks of the story.

Every fetch degrades gracefully, in the spirit of the quote chain in
:mod:`trader.paper`: a ticker whose bars cannot be fetched simply has no
signal and cannot qualify. Nothing here raises on bad market data.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from trader.profiles import CHAMPION, Profile

ET = ZoneInfo("America/New_York")

#: Entries close at the 15:55 flatten; each profile sets its own start
#: (the champion's is 10:00 ET — the first half hour is noise).
ENTRY_END = time(15, 55)

#: Minutes in the 9:30-16:00 regular session; the RVOL elapsed fraction.
SESSION_MINUTES = 390.0

#: A fetch of intraday bars for one ticker; None when unavailable.
BarsFn = Callable[[str], "pd.DataFrame | None"]

#: Whether a ticker reports earnings on a given Eastern date.
EarningsFn = Callable[[str, date], bool]

# -- the Playbook v6 crypto universe ------------------------------------------
#
# The crypto challenger trades a market that never closes, on 30-minute
# bars throughout. Two majors (BTC, ETH) run the champion exits at
# major-tier cost; the six altcoins run the tight exit rules at alt-tier
# cost (the tiers live in trader.session). Relative strength is measured
# against BTC, the anchor, the way the equity books measure it against
# SPY: an alt must be *beating Bitcoin*, not merely rising.

#: Every ticker the crypto book may trade: two majors, then the altcoins.
CRYPTO_UNIVERSE: list[str] = [
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "DOGE-USD",
    "ADA-USD",
    "AVAX-USD",
    "LINK-USD",
]

#: The majors: champion exits, 50bp fills. Everything else is an altcoin.
CRYPTO_MAJORS: tuple[str, ...] = ("BTC-USD", "ETH-USD")

#: The relative-strength anchor for the crypto book.
CRYPTO_ANCHOR = "BTC-USD"


def default_cache_path() -> Path:
    return Path(os.environ.get("TRADER_SIGNALS_CACHE", "paper/signals_cache.json"))


def _normalize(df: pd.DataFrame | None, only_date: date | None) -> pd.DataFrame | None:
    """Lowercase columns, an Eastern index, one optional date; None if unusable."""
    if df is None or df.empty:
        return None
    out = df.rename(columns={c: str(c).lower() for c in df.columns})
    if "close" not in out.columns or "volume" not in out.columns:
        return None
    idx = pd.DatetimeIndex(out.index)
    out.index = idx.tz_convert(ET) if idx.tz is not None else idx.tz_localize(ET)
    out = out.sort_index()
    if only_date is not None:
        out = out[[ts.date() == only_date for ts in out.index]]
    return out if not out.empty else None


def fetch_today_bars(ticker: str) -> pd.DataFrame | None:  # pragma: no cover - needs network
    """Today's 5-minute bars from yfinance; None when they cannot be had."""
    import yfinance as yf

    try:
        raw = yf.Ticker(ticker).history(period="1d", interval="5m", auto_adjust=False)
    except Exception:
        return None
    return _normalize(raw, datetime.now(ET).date())


def fetch_history_30m(ticker: str) -> pd.DataFrame | None:  # pragma: no cover - needs network
    """The last month of 30-minute bars from yfinance; None when unavailable."""
    import yfinance as yf

    try:
        raw = yf.Ticker(ticker).history(period="1mo", interval="30m", auto_adjust=False)
    except Exception:
        return None
    return _normalize(raw, None)


def fetch_crypto_today_bars(ticker: str) -> pd.DataFrame | None:  # pragma: no cover - needs network
    """The current Eastern day's 30-minute crypto bars; None when unavailable.

    Crypto trades around the clock, so "today" is the Eastern calendar
    day, midnight to now: five days of 30-minute bars fetched and sliced
    to that day (the equity book's 5-minute bars stop at 60 days back
    and, worse, at the close — useless for a 24/7 market).
    """
    import yfinance as yf

    try:
        raw = yf.Ticker(ticker).history(period="5d", interval="30m", auto_adjust=False)
    except Exception:
        return None
    return _normalize(raw, datetime.now(ET).date())


def fetch_crypto_history_30m(ticker: str) -> pd.DataFrame | None:  # pragma: no cover
    """Sixty days of 30-minute crypto bars from yfinance; None when unavailable."""
    import yfinance as yf

    try:
        raw = yf.Ticker(ticker).history(period="60d", interval="30m", auto_adjust=False)
    except Exception:
        return None
    return _normalize(raw, None)


def _as_date(value: Any) -> date | None:
    """One calendar value as a date; None when it cannot be read as one."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    as_date = getattr(value, "date", None)  # pandas Timestamps land here
    if callable(as_date):
        try:
            out = as_date()
        except Exception:
            return None
        return out if isinstance(out, date) else None
    return None


def _earnings_dates(calendar: Any) -> list[date]:
    """The earnings dates out of a yfinance calendar, in either of its shapes.

    Newer yfinance returns a dict like ``{"Earnings Date": [date, ...]}``;
    older versions return a DataFrame indexed by field name. Anything
    unreadable yields no dates — the veto fails open, never crashes.
    """
    values: list[Any] = []
    if isinstance(calendar, Mapping):
        for key in ("Earnings Date", "earningsDate", "earnings_date"):
            if key in calendar:
                raw = calendar[key]
                values = list(raw) if isinstance(raw, list | tuple) else [raw]
                break
    elif hasattr(calendar, "index") and hasattr(calendar, "loc"):
        try:
            if "Earnings Date" in calendar.index:
                values = list(calendar.loc["Earnings Date"])
        except Exception:
            values = []
    flat: list[Any] = []
    for value in values:  # the DataFrame shape nests the list inside a cell
        flat.extend(value) if isinstance(value, list | tuple) else flat.append(value)
    return [d for d in (_as_date(v) for v in flat) if d is not None]


def fetch_earnings_today(ticker: str, day: date) -> bool:  # pragma: no cover - needs network
    """True when the ticker's earnings date is ``day``. Fails open (False)."""
    import yfinance as yf

    try:
        calendar = yf.Ticker(ticker).calendar
    except Exception:
        return False
    return day in _earnings_dates(calendar)


def compute_vwap(bars: pd.DataFrame | None) -> float | None:
    """Session VWAP from the typical price, volume-weighted; None without volume."""
    if bars is None or bars.empty:
        return None
    volume = bars["volume"].astype(float)
    total = float(volume.sum())
    if total <= 0:
        return None
    if "high" in bars.columns and "low" in bars.columns:
        typical = (
            bars["high"].astype(float) + bars["low"].astype(float) + bars["close"].astype(float)
        ) / 3.0
    else:
        typical = bars["close"].astype(float)
    return float((typical * volume).sum() / total)


def _day_frames(history: pd.DataFrame, exclude: date | None) -> list[pd.DataFrame]:
    """The history split into per-day frames, oldest first, minus ``exclude``."""
    dates = [ts.date() for ts in pd.DatetimeIndex(history.index)]
    frames: list[pd.DataFrame] = []
    for day in sorted(set(dates)):
        if exclude is not None and day == exclude:
            continue
        frame = history[[d == day for d in dates]].sort_index()
        if not frame.empty:
            frames.append(frame)
    return frames


def compute_noise_bands(
    history: pd.DataFrame | None,
    *,
    days: int = 14,
    exclude: date | None = None,
) -> dict[tuple[int, int], float]:
    """The noise band per 30-minute slot: how far price normally strays.

    For each of the last ``days`` trading days in ``history`` and each
    30-minute slot, the band contribution is |close at the slot - the day's
    open| / the day's open; the band is the mean over days. Slots are keyed
    by (hour, minute) of the bar's start, Eastern.
    """
    if history is None or history.empty:
        return {}
    frames = _day_frames(history, exclude)[-days:]
    samples: dict[tuple[int, int], list[float]] = {}
    for frame in frames:
        day_open = float(frame["open"].iloc[0])
        if day_open <= 0:
            continue
        for ts, close in zip(frame.index, frame["close"].astype(float), strict=True):
            slot = (ts.hour, ts.minute)
            samples.setdefault(slot, []).append(abs(float(close) - day_open) / day_open)
    return {slot: sum(values) / len(values) for slot, values in samples.items()}


def avg_daily_volume(
    history: pd.DataFrame | None,
    *,
    days: int = 20,
    exclude: date | None = None,
) -> float | None:
    """Mean total daily volume over the last ``days`` trading days."""
    if history is None or history.empty:
        return None
    frames = _day_frames(history, exclude)[-days:]
    if not frames:
        return None
    totals = [float(frame["volume"].astype(float).sum()) for frame in frames]
    return sum(totals) / len(totals)


def avg_cumulative_volume(
    history: pd.DataFrame | None, *, days: int = 20, exclude: date | None = None
) -> dict[str, float]:
    """Mean cumulative volume at each slot over the last ``days`` days.

    The crypto RVOL denominator: for every (hour, minute) slot of the
    day, the average — over the prior ``days`` complete Eastern days in
    ``history`` — of that day's volume summed through the slot. The
    equity book's RVOL divides by a fixed clock-window average instead,
    which a market with no open or close cannot use. ``exclude`` drops
    one day (today, in practice) so a partial day never dilutes its own
    baseline.
    """
    if history is None or history.empty:
        return {}
    totals: dict[str, list[float]] = {}
    for frame in _day_frames(history, exclude)[-days:]:
        cumulative = frame["volume"].astype(float).cumsum()
        for ts, volume in zip(frame.index, cumulative, strict=True):
            key = f"{ts.hour}:{ts.minute:02d}"
            totals.setdefault(key, []).append(float(volume))
    return {slot: sum(values) / len(values) for slot, values in totals.items()}


class BandCache:
    """Per-day noise bands and average volume, cached on disk by date.

    The 30-minute history behind the bands changes only once a day, so it
    is computed at most once per ticker per day and kept in one small JSON
    file next to the paper account's state.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_cache_path()
        self._data: dict[str, Any] | None = None

    def _read(self) -> dict[str, Any]:
        if self._data is None:
            try:
                data = json.loads(self.path.read_text())
                self._data = data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                self._data = {}
        return self._data

    def _write(self) -> None:
        data = self._data or {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(json.dumps(data, allow_nan=False) + "\n")
        os.replace(tmp, self.path)

    def get(
        self,
        ticker: str,
        day: date,
        history_fn: BarsFn = fetch_history_30m,
    ) -> dict[str, Any]:
        """``{"bands": {...}, "bands_7": {...}, "avg_daily_volume": float|None}``.

        Two band lookbacks are kept — the champion's 14 days and the
        loose challenger's 7 (Playbook v4) — computed from the same single
        history fetch, so a second lookback costs no extra network.
        """
        data = self._read()
        entry = data.get(ticker, {}).get(day.isoformat())
        if entry is None or "bands" not in entry or "bands_7" not in entry:
            history = history_fn(ticker)

            def by_slot(bands: dict[tuple[int, int], float]) -> dict[str, float]:
                return {f"{h}:{m:02d}": round(v, 6) for (h, m), v in sorted(bands.items())}

            merged = dict(entry or {})
            merged.update(
                bands=by_slot(compute_noise_bands(history, exclude=day)),
                bands_7=by_slot(compute_noise_bands(history, days=7, exclude=day)),
                avg_daily_volume=avg_daily_volume(history, exclude=day),
            )
            data.setdefault(ticker, {})[day.isoformat()] = merged
            self._write()
            entry = merged
        return dict(entry)

    def get_crypto(
        self,
        ticker: str,
        day: date,
        history_fn: BarsFn = fetch_crypto_history_30m,
    ) -> dict[str, Any]:
        """``{"crypto_bands": {...}, "crypto_avg_cum_volume": {...}}`` for a day.

        The crypto book's baselines, cached in the same file under the
        same once-per-ticker-per-day discipline: the 14-day noise bands
        over the full 24-hour Eastern day, and the 20-day average
        cumulative volume per slot that crypto RVOL divides by.
        """
        data = self._read()
        entry = data.get(ticker, {}).get(day.isoformat())
        if entry is None or "crypto_bands" not in entry or "crypto_avg_cum_volume" not in entry:
            history = history_fn(ticker)

            def by_slot(bands: dict[tuple[int, int], float]) -> dict[str, float]:
                return {f"{h}:{m:02d}": round(v, 6) for (h, m), v in sorted(bands.items())}

            merged = dict(entry or {})
            merged.update(
                crypto_bands=by_slot(compute_noise_bands(history, exclude=day)),
                crypto_avg_cum_volume={
                    slot: round(value, 2)
                    for slot, value in avg_cumulative_volume(history, exclude=day).items()
                },
            )
            data.setdefault(ticker, {})[day.isoformat()] = merged
            self._write()
            entry = merged
        return dict(entry)

    def earnings_today(
        self,
        ticker: str,
        day: date,
        earnings_fn: EarningsFn = fetch_earnings_today,
    ) -> bool:
        """Whether the ticker reports earnings on ``day``, cached per day.

        Shares the bands' once-per-ticker-per-day discipline and their
        file. A failing fetch reads as no earnings (the veto fails open)
        and is cached like any other answer.
        """
        data = self._read()
        entry = data.get(ticker, {}).get(day.isoformat())
        if entry is not None and "earnings_today" in entry:
            return bool(entry["earnings_today"])
        try:
            value = bool(earnings_fn(ticker, day))
        except Exception:
            value = False
        if entry is None:
            entry = {}
            data.setdefault(ticker, {})[day.isoformat()] = entry
        entry["earnings_today"] = value
        self._write()
        return value


def slot_for(now: datetime) -> tuple[int, int]:
    """The 30-minute slot a moment falls in: (hour, minute floored to :00/:30)."""
    now = now.astimezone(ET)
    return (now.hour, (now.minute // 30) * 30)


def elapsed_fraction(now: datetime) -> float:
    """How much of the 9:30-16:00 session has elapsed, 0.0 to 1.0."""
    now = now.astimezone(ET)
    minutes = now.hour * 60 + now.minute - (9 * 60 + 30)
    return min(1.0, max(0.0, minutes / SESSION_MINUTES))


def _blank(ticker: str) -> dict[str, Any]:
    return {
        "ticker": ticker,
        "price": None,
        "day_open": None,
        "vwap": None,
        "volume_today": None,
        "ret_from_open": None,
        "rs": None,
        "rs_rank": None,
        "rvol": None,
        "band_pct": None,
        "band_pct_7": None,
        "earnings_today": False,
    }


def build_signals(
    tickers: list[str],
    now: datetime,
    *,
    today_fn: BarsFn = fetch_today_bars,
    history_fn: BarsFn = fetch_history_30m,
    earnings_fn: EarningsFn = fetch_earnings_today,
    cache: BandCache | None = None,
) -> dict[str, dict[str, Any]]:
    """One signal snapshot per ticker: price, VWAP, band, RS rank, RVOL.

    Relative strength is the ticker's return from today's open minus
    SPY's; ranks run over every ticker with a return, strongest first.
    A ticker whose bars cannot be fetched keeps an all-None snapshot and
    so can never qualify — missing data is a veto, never a crash.
    """
    now = now.astimezone(ET)
    cache = cache if cache is not None else BandCache()
    slot = slot_for(now)
    elapsed = elapsed_fraction(now)
    signals: dict[str, dict[str, Any]] = {}
    for raw in tickers:
        ticker = raw.strip().upper()
        if ticker in signals:
            continue
        sig = _blank(ticker)
        try:
            bars = today_fn(ticker)
        except Exception:
            bars = None
        if bars is not None and not bars.empty:
            price = float(bars["close"].iloc[-1])
            day_open = float(bars["open"].iloc[0])
            volume_today = float(bars["volume"].astype(float).sum())
            sig.update(
                price=price,
                day_open=day_open,
                vwap=compute_vwap(bars),
                volume_today=volume_today,
                ret_from_open=price / day_open - 1.0 if day_open > 0 else None,
            )
            try:
                entry = cache.get(ticker, now.date(), history_fn)
            except Exception:
                entry = {"bands": {}, "avg_daily_volume": None}
            bands: Mapping[str, Any] = entry.get("bands") or {}
            band = bands.get(f"{slot[0]}:{slot[1]:02d}")
            sig["band_pct"] = float(band) if band is not None else None
            bands_7: Mapping[str, Any] = entry.get("bands_7") or {}
            band_7 = bands_7.get(f"{slot[0]}:{slot[1]:02d}")
            sig["band_pct_7"] = float(band_7) if band_7 is not None else None
            avg_volume = entry.get("avg_daily_volume")
            if avg_volume and elapsed > 0:
                sig["rvol"] = volume_today / (float(avg_volume) * elapsed)
            try:
                sig["earnings_today"] = cache.earnings_today(ticker, now.date(), earnings_fn)
            except Exception:
                sig["earnings_today"] = False
        signals[ticker] = sig
    spy = signals.get("SPY")
    spy_ret = spy.get("ret_from_open") if spy else None
    ranked = sorted(
        (t for t, s in signals.items() if s["ret_from_open"] is not None),
        key=lambda t: float(signals[t]["ret_from_open"]),
        reverse=True,
    )
    for rank, ticker in enumerate(ranked, start=1):
        signals[ticker]["rs_rank"] = rank
        if spy_ret is not None:
            signals[ticker]["rs"] = float(signals[ticker]["ret_from_open"]) - float(spy_ret)
    return signals


def _gate_passes(sig: Mapping[str, Any], profile: Profile = CHAMPION) -> bool:
    """Every entry gate except the earnings veto, under one profile.

    The profile picks the band (its lookback's column of the snapshot),
    the relative-strength depth and the volume bar; the shape of the
    test — above the band *and* above VWAP — is the same for everyone.
    """
    price, vwap = sig.get("price"), sig.get("vwap")
    day_open = sig.get("day_open")
    rank, rvol = sig.get("rs_rank"), sig.get("rvol")
    if profile.band_days == 14:
        band = sig.get("band_pct")
    elif profile.band_days == 7:
        band = sig.get("band_pct_7")
    else:  # pragma: no cover - only the two cached lookbacks exist
        band = None
    if price is None or vwap is None or day_open is None:
        return False
    if band is None or rank is None or rvol is None:
        return False
    if not (math.isfinite(price) and math.isfinite(vwap) and float(day_open) > 0):
        return False
    above_band = price > float(day_open) * (1.0 + float(band))
    return bool(
        above_band and price > vwap and rank <= profile.rs_top_n and rvol >= profile.rvol_min
    )


def _candidate(sig: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ticker": sig["ticker"],
        "price": sig.get("price"),
        "vwap": sig.get("vwap"),
        "day_open": sig.get("day_open"),
        "band_pct": sig.get("band_pct"),
        "ret_from_open": sig.get("ret_from_open"),
        "rs": sig.get("rs"),
        "rs_rank": sig.get("rs_rank"),
        "rvol": sig.get("rvol"),
    }


def qualified_candidates(
    signals: Mapping[str, Mapping[str, Any]],
    now: datetime,
    profile: Profile = CHAMPION,
) -> list[dict[str, Any]]:
    """The tickers that pass every entry gate right now, strongest first.

    A candidate must be trading above its noise band for this time of day
    *and* above its session VWAP, rank among the profile's top names by
    relative strength, and be trading at at least the profile's volume
    pace. Entries exist only between the profile's entry start and the
    15:55 flatten, on weekdays. Anything missing a number is not
    qualified — and neither is a ticker reporting earnings today
    (Playbook v3): an earnings print is a coin flip, not momentum.
    """
    now = now.astimezone(ET)
    if now.weekday() >= 5 or not (profile.entry_start <= now.time() < ENTRY_END):
        return []
    out = [
        _candidate(sig)
        for sig in signals.values()
        if _gate_passes(sig, profile) and not sig.get("earnings_today")
    ]
    return sorted(out, key=lambda c: int(c["rs_rank"]))


def vetoed_candidates(
    signals: Mapping[str, Mapping[str, Any]],
    now: datetime,
    profile: Profile = CHAMPION,
) -> list[dict[str, Any]]:
    """Would-be candidates blocked only by the earnings veto, strongest first.

    These pass every gate in :func:`qualified_candidates` (under the same
    profile) except that the ticker reports earnings today, so the
    session record can name exactly what the veto cost the day.
    """
    now = now.astimezone(ET)
    if now.weekday() >= 5 or not (profile.entry_start <= now.time() < ENTRY_END):
        return []
    out = [
        _candidate(sig)
        for sig in signals.values()
        if _gate_passes(sig, profile) and sig.get("earnings_today")
    ]
    return sorted(out, key=lambda c: int(c["rs_rank"]))


def build_crypto_signals(
    tickers: list[str],
    now: datetime,
    *,
    today_fn: BarsFn = fetch_crypto_today_bars,
    history_fn: BarsFn = fetch_crypto_history_30m,
    cache: BandCache | None = None,
) -> dict[str, dict[str, Any]]:
    """One signal snapshot per crypto ticker, on the Eastern calendar day.

    The same snapshot shape as :func:`build_signals`, adapted to a
    market that never opens or closes: the day is the Eastern calendar
    day, the day open is its first 30-minute bar, VWAP runs over the
    day's bars, and RVOL divides the volume so far today by the average
    *cumulative* volume at this same slot over prior days — there is no
    session to scale by. Relative strength is measured against BTC the
    way the equity books measure it against SPY: ``rs`` is the ticker's
    return from the day open minus BTC's (BTC's own rs is 0). A ticker
    whose bars cannot be fetched keeps an all-None snapshot and so can
    never qualify.
    """
    now = now.astimezone(ET)
    cache = cache if cache is not None else BandCache()
    slot = slot_for(now)
    slot_key = f"{slot[0]}:{slot[1]:02d}"
    signals: dict[str, dict[str, Any]] = {}
    for raw in tickers:
        ticker = raw.strip().upper()
        if ticker in signals:
            continue
        sig = _blank(ticker)
        try:
            bars = today_fn(ticker)
        except Exception:
            bars = None
        if bars is not None and not bars.empty:
            price = float(bars["close"].iloc[-1])
            day_open = float(bars["open"].iloc[0])
            volume_today = float(bars["volume"].astype(float).sum())
            sig.update(
                price=price,
                day_open=day_open,
                vwap=compute_vwap(bars),
                volume_today=volume_today,
                ret_from_open=price / day_open - 1.0 if day_open > 0 else None,
            )
            try:
                entry = cache.get_crypto(ticker, now.date(), history_fn)
            except Exception:
                entry = {"crypto_bands": {}, "crypto_avg_cum_volume": {}}
            bands: Mapping[str, Any] = entry.get("crypto_bands") or {}
            band = bands.get(slot_key)
            sig["band_pct"] = float(band) if band is not None else None
            avg_cum: Mapping[str, Any] = entry.get("crypto_avg_cum_volume") or {}
            avg_volume = avg_cum.get(slot_key)
            if avg_volume:
                sig["rvol"] = volume_today / float(avg_volume)
        signals[ticker] = sig
    anchor = signals.get(CRYPTO_ANCHOR)
    anchor_ret = anchor.get("ret_from_open") if anchor else None
    ranked = sorted(
        (t for t, s in signals.items() if s["ret_from_open"] is not None),
        key=lambda t: float(signals[t]["ret_from_open"]),
        reverse=True,
    )
    for rank, ticker in enumerate(ranked, start=1):
        signals[ticker]["rs_rank"] = rank
        if anchor_ret is not None:
            signals[ticker]["rs"] = float(signals[ticker]["ret_from_open"]) - float(anchor_ret)
    return signals


def crypto_qualified_candidates(
    signals: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The crypto tickers passing every champion gate right now, strongest first.

    The champion gates unchanged — above the noise band and above VWAP,
    top-3 by relative strength, RVOL at least 1.0 — plus the anchor
    rule: an altcoin must be *beating Bitcoin* (``rs > 0``), not merely
    rising; BTC itself qualifies on its own gates. There is no entry
    window and no earnings veto: the market never closes and coins do
    not report earnings.
    """
    out = [
        _candidate(sig)
        for sig in signals.values()
        if _gate_passes(sig, CHAMPION)
        and (sig["ticker"] == CRYPTO_ANCHOR or (sig.get("rs") is not None and float(sig["rs"]) > 0))
    ]
    return sorted(out, key=lambda c: int(c["rs_rank"]))
