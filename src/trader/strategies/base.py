"""What a strategy is, and a check that it does not peek at the future."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import numpy as np
import pandas as pd

from trader.data import PriceData


class LookAheadError(AssertionError):
    """A strategy's weight for some day changed when later bars were removed."""


class Strategy(ABC):
    """Base class for every strategy.

    Subclasses set ``name``, store their settings in ``self.params`` and
    implement :meth:`target_weights`. The weight for day *t* may only use
    bars up to and including day *t*; the engine trades it at the next open.
    Use :func:`assert_causal` (the test suite does) to prove that holds.
    """

    name: str = "strategy"

    def __init__(self, **params: Any) -> None:
        self.params: dict[str, Any] = dict(params)

    @abstractmethod
    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        """Fraction of equity to hold in each ticker, one row per date.

        Rows may be NaN during warm-up (treated as all cash). Long-only
        weights summing to at most 1 are the default the engine accepts.
        """

    def describe(self) -> str:
        args = ", ".join(f"{k}={v}" for k, v in sorted(self.params.items()))
        return f"{self.name}({args})"


def assert_causal(
    strategy: Strategy, prices: PriceData, n_cuts: int = 8, seed: int = 0, atol: float = 1e-10
) -> None:
    """Raise :class:`LookAheadError` if ``strategy`` uses future bars.

    Computes weights on the full history, then on histories cut off at
    random dates, and checks that every weight up to the cut is unchanged.
    It also scrambles everything after the cut, so a strategy that reads
    future rows by position is caught too.
    """
    full = strategy.target_weights(prices).astype(float)
    dates = prices.dates
    rng = np.random.default_rng(seed)
    lo = min(len(dates) - 1, max(1, len(dates) // 10))
    cuts = sorted(set(rng.integers(lo, len(dates) - 1, size=n_cuts).tolist()))
    for cut in cuts:
        cut_date = dates[cut]
        truncated = strategy.target_weights(prices.slice(None, cut_date)).astype(float)
        scrambled_prices = _scramble_after(prices, cut, rng)
        scrambled = strategy.target_weights(scrambled_prices).astype(float).loc[:cut_date]
        expected = full.loc[:cut_date]
        for label, got in (("truncated", truncated), ("scrambled", scrambled)):
            got = got.reindex_like(expected)
            diff = (got.fillna(0.0) - expected.fillna(0.0)).abs()
            nan_mismatch = got.isna() != expected.isna()
            if (diff > atol).any().any() or nan_mismatch.any().any():
                bad = diff.max(axis=1)
                first = bad[bad > atol].index.min() if (bad > atol).any() else None
                raise LookAheadError(
                    f"{strategy.describe()}: weights up to {cut_date.date()} change when later "
                    f"bars are {label}" + (f" (first at {first.date()})" if first else "")
                )


def _scramble_after(prices: PriceData, cut: int, rng: np.random.Generator) -> PriceData:
    values = np.ones(len(prices.dates))
    values[cut + 1 :] = rng.uniform(0.5, 1.5, size=len(values) - cut - 1)
    factor = pd.Series(values, index=prices.dates)

    def scale(df: pd.DataFrame) -> pd.DataFrame:
        return df.mul(factor, axis=0)

    return PriceData(
        open=scale(prices.open),
        high=scale(prices.high),
        low=scale(prices.low),
        close=scale(prices.close),
        volume=prices.volume,
    )
