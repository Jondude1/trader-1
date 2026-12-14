from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from trader.data import PriceData


def make_bars(
    n: int = 600,
    seed: int = 0,
    drift: float = 0.0003,
    vol: float = 0.012,
    start: str = "2010-01-04",
    price: float = 100.0,
) -> pd.DataFrame:
    """Synthetic daily bars: overnight gap plus intraday move, valid high/low."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n)
    gap = rng.normal(drift / 2, vol / 3, n)
    intraday = rng.normal(drift / 2, vol, n)
    close = np.empty(n)
    open_ = np.empty(n)
    prev = price
    for i in range(n):
        open_[i] = prev * np.exp(gap[i])
        close[i] = open_[i] * np.exp(intraday[i])
        prev = close[i]
    hi = np.maximum(open_, close) * (1 + rng.uniform(0, 0.005, n))
    lo = np.minimum(open_, close) * (1 - rng.uniform(0, 0.005, n))
    vol_ = rng.integers(1_000_000, 5_000_000, n).astype(float)
    return pd.DataFrame(
        {"open": open_, "high": hi, "low": lo, "close": close, "volume": vol_},
        index=pd.DatetimeIndex(dates, name="date"),
    )


@pytest.fixture
def one() -> PriceData:
    return PriceData.from_bars({"AAA": make_bars(seed=1)})


@pytest.fixture
def three() -> PriceData:
    return PriceData.from_bars(
        {
            "AAA": make_bars(seed=1),
            "BBB": make_bars(seed=2, drift=-0.0002),
            "CCC": make_bars(seed=3, vol=0.02),
        }
    )


@pytest.fixture
def long_one() -> PriceData:
    return PriceData.from_bars({"AAA": make_bars(n=2600, seed=7)})
