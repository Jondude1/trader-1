"""A slow trend-following example: hold a ticker while it is above its moving average.

Hypothesis (write this down before testing, per the research plan): prices
trend because investors under-react to news and then pile in late, so an
asset trading above its long average tends to keep rising, and stepping
aside when it falls below the average avoids the worst of long bear markets.
The expected payoff is smaller drawdowns, not higher returns; it usually
lags buy-and-hold in strong bull markets and loses a little on whipsaws.
"""

from __future__ import annotations

import pandas as pd

from trader.data import PriceData
from trader.strategies.base import Strategy


class SmaTrend(Strategy):
    """Equal-weight each ticker whose close is above its ``lookback``-day average.

    Tickers below their average sit in cash. ``band`` adds a buffer (for
    example 0.01 = 1%) so the signal only flips on a clear cross, which cuts
    whipsaw trades and their costs.
    """

    name = "sma_trend"

    def __init__(self, lookback: int = 200, band: float = 0.0) -> None:
        if int(lookback) < 2:
            raise ValueError("lookback must be at least 2")
        if not 0 <= float(band) < 0.5:
            raise ValueError("band must be between 0 and 0.5")
        super().__init__(lookback=int(lookback), band=float(band))
        self.lookback = int(lookback)
        self.band = float(band)

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        close = prices.close
        sma = close.rolling(self.lookback, min_periods=self.lookback).mean()
        above = close > sma * (1 + self.band)
        below = close < sma * (1 - self.band)
        # Inside the band, keep yesterday's state (hysteresis).
        state = pd.DataFrame(float("nan"), index=close.index, columns=close.columns)
        state = state.mask(above, 1.0).mask(below, 0.0).ffill()
        state = state.where(sma.notna())
        weight_each = 1.0 / len(prices.tickers)
        return state * weight_each
