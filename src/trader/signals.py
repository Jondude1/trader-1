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

ET = ZoneInfo("America/New_York")

#: Entries open no earlier than 10:00 ET (the first half hour is noise) and
#: no later than the 15:55 flatten.
ENTRY_START = time(10, 0)
ENTRY_END = time(15, 55)

#: Minutes in the 9:30-16:00 regular session; the RVOL elapsed fraction.
SESSION_MINUTES = 390.0

#: A fetch of intraday bars for one ticker; None when unavailable.
BarsFn = Callable[[str], "pd.DataFrame | None"]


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
        """``{"bands": {"9:30": fraction, ...}, "avg_daily_volume": float|None}``."""
        data = self._read()
        entry = data.get(ticker, {}).get(day.isoformat())
        if entry is None:
            history = history_fn(ticker)
            bands = compute_noise_bands(history, exclude=day)
            entry = {
                "bands": {f"{h}:{m:02d}": round(v, 6) for (h, m), v in sorted(bands.items())},
                "avg_daily_volume": avg_daily_volume(history, exclude=day),
            }
            data.setdefault(ticker, {})[day.isoformat()] = entry
            self._write()
        return dict(entry)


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
    }


def build_signals(
    tickers: list[str],
    now: datetime,
    *,
    today_fn: BarsFn = fetch_today_bars,
    history_fn: BarsFn = fetch_history_30m,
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
            avg_volume = entry.get("avg_daily_volume")
            if avg_volume and elapsed > 0:
                sig["rvol"] = volume_today / (float(avg_volume) * elapsed)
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


def qualified_candidates(
    signals: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """The tickers that pass every entry gate right now, strongest first.

    A candidate must be trading above its noise band for this time of day
    *and* above its session VWAP, rank in the universe's top three by
    relative strength, and be trading at at least its usual pace (RVOL
    ≥ 1). Entries exist only between 10:00 and the 15:55 flatten, on
    weekdays. Anything missing a number is not qualified.
    """
    now = now.astimezone(ET)
    if now.weekday() >= 5 or not (ENTRY_START <= now.time() < ENTRY_END):
        return []
    out: list[dict[str, Any]] = []
    for sig in signals.values():
        price, vwap = sig.get("price"), sig.get("vwap")
        day_open, band = sig.get("day_open"), sig.get("band_pct")
        rank, rvol = sig.get("rs_rank"), sig.get("rvol")
        if price is None or vwap is None or day_open is None:
            continue
        if band is None or rank is None or rvol is None:
            continue
        if not (math.isfinite(price) and math.isfinite(vwap) and float(day_open) > 0):
            continue
        above_band = price > float(day_open) * (1.0 + float(band))
        if above_band and price > vwap and rank <= 3 and rvol >= 1.0:
            out.append(
                {
                    "ticker": sig["ticker"],
                    "price": price,
                    "vwap": vwap,
                    "day_open": day_open,
                    "band_pct": band,
                    "ret_from_open": sig.get("ret_from_open"),
                    "rs": sig.get("rs"),
                    "rs_rank": rank,
                    "rvol": rvol,
                }
            )
    return sorted(out, key=lambda c: int(c["rs_rank"]))
