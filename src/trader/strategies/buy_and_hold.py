"""The benchmark every other strategy has to beat."""

from __future__ import annotations

import pandas as pd

from trader.data import PriceData
from trader.strategies.base import Strategy


class BuyAndHold(Strategy):
    """Buy once at the first open and hold.

    With no ``weights`` given, each ticker gets an equal share. Weights are
    only traded when they change, so this buys once and then lets the
    positions drift with the market.
    """

    name = "buy_and_hold"

    def __init__(self, weights: dict[str, float] | None = None) -> None:
        super().__init__(weights=weights)
        if weights is not None:
            if any(v < 0 for v in weights.values()):
                raise ValueError("weights cannot be negative")
            if sum(weights.values()) > 1 + 1e-9:
                raise ValueError("weights add up to more than 1")
        self.weights = {k.upper(): float(v) for k, v in (weights or {}).items()}

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        tickers = prices.tickers
        if self.weights:
            unknown = set(self.weights) - set(tickers)
            if unknown:
                raise ValueError(f"weights name tickers that aren't loaded: {sorted(unknown)}")
            row = {t: self.weights.get(t, 0.0) for t in tickers}
        else:
            row = {t: 1.0 / len(tickers) for t in tickers}
        return pd.DataFrame([row] * len(prices.dates), index=prices.dates, columns=tickers)
