"""Loading, validating and caching daily price data.

Every source ends up in the same shape: one CSV per ticker with columns
``date, open, high, low, close, volume``, adjusted for splits and dividends,
one row per trading day. :class:`PriceData` aligns several tickers on the
dates they all share, so a strategy never sees a price for a day on which
another of its tickers did not trade.

Sources:

* ``csv``: files you already have (``<data_dir>/<TICKER>.csv``).
* ``yahoo``: Yahoo Finance through the optional ``yfinance`` package
  (``pip install -e .[yahoo]``). Prices are auto-adjusted.
* ``stooq``: Stooq's free daily CSV download, no key needed.

Downloads are cached under ``data/cache/<source>/`` and reused unless
``refresh=True``.
"""

from __future__ import annotations

import datetime as dt
import io
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "volume")
PRICE_FIELDS: tuple[str, ...] = ("open", "high", "low", "close")
DEFAULT_CACHE = Path("data") / "cache"
SOURCES: tuple[str, ...] = ("csv", "yahoo", "stooq")

#: Anything pandas accepts as a date: "2020-01-31", a Timestamp, a date, or None.
DateLike = str | dt.date | pd.Timestamp | None


class DataError(ValueError):
    """Raised when price data is missing, malformed or fails a sanity check."""


def validate_bars(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Return a cleaned copy of one ticker's bars, or raise :class:`DataError`.

    Checks: required columns present, a date index that is unique and
    increasing, no missing prices, every price above zero, and each bar's
    open and close inside its low/high range (small rounding allowed).
    """
    missing = [c for c in ("open", "close") if c not in df.columns]
    if missing:
        raise DataError(f"{ticker}: missing columns {missing}")
    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        raise DataError(f"{ticker}: index must be dates")
    out.index = out.index.tz_localize(None) if out.index.tz is not None else out.index
    out.index = out.index.normalize()
    out.index.name = "date"
    if len(out) == 0:
        raise DataError(f"{ticker}: no rows")
    if out.index.has_duplicates:
        dupes = out.index[out.index.duplicated()].unique()[:3]
        raise DataError(f"{ticker}: duplicate dates, e.g. {[d.date() for d in dupes]}")
    if not out.index.is_monotonic_increasing:
        raise DataError(f"{ticker}: dates are not in increasing order")
    for col in FIELDS:
        if col not in out.columns:
            out[col] = np.nan if col != "volume" else 0.0
    out = out[list(FIELDS)].astype(float)
    if out[["open", "close"]].isna().any().any():
        bad = out.index[out[["open", "close"]].isna().any(axis=1)][:3]
        raise DataError(f"{ticker}: missing open/close on {[d.date() for d in bad]}")
    # Fill a missing high/low from open/close so range checks still work.
    oc_max = out[["open", "close"]].max(axis=1)
    oc_min = out[["open", "close"]].min(axis=1)
    out["high"] = out["high"].fillna(oc_max)
    out["low"] = out["low"].fillna(oc_min)
    if (out[list(PRICE_FIELDS)] <= 0).any().any():
        raise DataError(f"{ticker}: prices must be above zero")
    tol = 1e-6 * out["close"].abs().max()
    if ((out["high"] + tol) < oc_max).any() or ((out["low"] - tol) > oc_min).any():
        bad = out.index[((out["high"] + tol) < oc_max) | ((out["low"] - tol) > oc_min)][:3]
        raise DataError(f"{ticker}: open/close outside the day's high-low on {list(bad.date)}")
    out["volume"] = out["volume"].fillna(0.0)
    return out


def read_bars_csv(source: str | Path | io.StringIO, ticker: str) -> pd.DataFrame:
    """Parse a bar CSV with a date column and open/high/low/close/volume columns.

    Column names are matched case-insensitively, so Yahoo, Stooq and most
    broker exports load without editing.
    """
    try:
        raw = pd.read_csv(source)
    except (pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
        raise DataError(f"{ticker}: could not parse CSV ({exc})") from exc
    raw.columns = [str(c).strip().lower().replace(" ", "_") for c in raw.columns]
    date_col = next(
        (c for c in ("date", "datetime", "timestamp", "time") if c in raw.columns), None
    )
    if date_col is None:
        raise DataError(f"{ticker}: CSV has no date column (got {list(raw.columns)})")
    try:
        raw[date_col] = pd.to_datetime(raw[date_col], utc=False)
    except (ValueError, TypeError) as exc:
        raise DataError(f"{ticker}: unreadable dates ({exc})") from exc
    raw = raw.set_index(date_col).sort_index()
    return validate_bars(raw, ticker)


def write_bars_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index_label="date", float_format="%.10g")


def _stooq_symbol(ticker: str) -> str:
    t = ticker.lower()
    return t if "." in t or t.startswith("^") else f"{t}.us"


def fetch_stooq(ticker: str, opener: object | None = None) -> pd.DataFrame:
    """Download a ticker's full daily history from Stooq (split/dividend adjusted)."""
    url = f"https://stooq.com/q/d/l/?s={_stooq_symbol(ticker)}&i=d"
    open_url = opener if opener is not None else urllib.request.urlopen
    try:
        with open_url(url, timeout=30) as resp:  # type: ignore[operator]
            text = resp.read().decode("utf-8", errors="replace")
    except OSError as exc:
        raise DataError(f"{ticker}: Stooq download failed ({exc})") from exc
    if not text.strip() or text.strip().lower().startswith(("no data", "<")):
        raise DataError(f"{ticker}: Stooq returned no data (check the symbol)")
    return read_bars_csv(io.StringIO(text), ticker)


def fetch_yahoo(ticker: str) -> pd.DataFrame:  # pragma: no cover - needs network
    """Download a ticker's full daily history from Yahoo Finance via yfinance."""
    try:
        import yfinance as yf
    except ImportError as exc:
        raise DataError("yfinance is not installed; run: pip install -e .[yahoo]") from exc
    try:
        raw = yf.download(
            ticker, period="max", interval="1d", auto_adjust=True, progress=False, threads=False
        )
    except Exception as exc:  # yfinance raises many types
        raise DataError(f"{ticker}: Yahoo download failed ({exc})") from exc
    if raw is None or raw.empty:
        raise DataError(f"{ticker}: Yahoo returned no data (check the symbol)")
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    raw.columns = [str(c).lower() for c in raw.columns]
    raw.index = pd.DatetimeIndex(raw.index)
    return validate_bars(raw.dropna(subset=["open", "close"]), ticker)


def load_ticker(
    ticker: str,
    source: str = "csv",
    data_dir: str | Path = "data",
    cache_dir: str | Path = DEFAULT_CACHE,
    refresh: bool = False,
) -> pd.DataFrame:
    """Load one ticker's validated bars from a source, using the cache for downloads."""
    ticker = ticker.upper()
    if source == "csv":
        path = Path(data_dir) / f"{ticker}.csv"
        if not path.exists():
            raise DataError(f"{ticker}: no file at {path}")
        return read_bars_csv(path, ticker)
    if source not in SOURCES:
        raise DataError(f"unknown source {source!r}; choose one of {SOURCES}")
    cached = Path(cache_dir) / source / f"{ticker}.csv"
    if cached.exists() and not refresh:
        return read_bars_csv(cached, ticker)
    bars = fetch_stooq(ticker) if source == "stooq" else fetch_yahoo(ticker)
    write_bars_csv(bars, cached)
    return bars


@dataclass(frozen=True)
class PriceData:
    """Aligned daily bars for one or more tickers.

    Each field is a DataFrame indexed by date with one column per ticker.
    Only dates on which every ticker has a bar are kept.
    """

    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame

    @classmethod
    def from_bars(cls, bars: Mapping[str, pd.DataFrame]) -> PriceData:
        if not bars:
            raise DataError("no tickers given")
        cleaned = {t.upper(): validate_bars(df, t) for t, df in bars.items()}
        common: pd.DatetimeIndex | None = None
        for df in cleaned.values():
            idx = pd.DatetimeIndex(df.index)
            common = idx if common is None else common.intersection(idx)
        assert common is not None
        if len(common) < 2:
            raise DataError("the tickers share fewer than 2 trading days")
        fields = {
            f: pd.DataFrame({t: df.loc[common, f] for t, df in cleaned.items()}) for f in FIELDS
        }
        return cls(**fields)

    @property
    def tickers(self) -> list[str]:
        return [str(c) for c in self.close.columns]

    @property
    def dates(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(self.close.index)

    def slice(self, start: DateLike = None, end: DateLike = None) -> PriceData:
        """Rows from ``start`` to ``end`` inclusive (either may be None)."""
        sl = slice(start, end)
        return PriceData(
            open=self.open.loc[sl],
            high=self.high.loc[sl],
            low=self.low.loc[sl],
            close=self.close.loc[sl],
            volume=self.volume.loc[sl],
        )

    def select(self, tickers: Iterable[str]) -> PriceData:
        cols = [t.upper() for t in tickers]
        return PriceData(
            open=self.open[cols],
            high=self.high[cols],
            low=self.low[cols],
            close=self.close[cols],
            volume=self.volume[cols],
        )


def load_prices(
    tickers: Iterable[str],
    source: str = "csv",
    data_dir: str | Path = "data",
    cache_dir: str | Path = DEFAULT_CACHE,
    refresh: bool = False,
) -> PriceData:
    """Load and align several tickers."""
    tickers = list(dict.fromkeys(t.upper() for t in tickers))
    bars = {
        t: load_ticker(t, source=source, data_dir=data_dir, cache_dir=cache_dir, refresh=refresh)
        for t in tickers
    }
    return PriceData.from_bars(bars)
