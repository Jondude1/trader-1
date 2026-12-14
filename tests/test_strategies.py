from __future__ import annotations

import pandas as pd
import pytest

from trader.data import PriceData
from trader.strategies import (
    REGISTRY,
    BuyAndHold,
    LookAheadError,
    SmaTrend,
    Strategy,
    assert_causal,
    make_strategy,
)


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_builtin_strategy_is_causal(name: str, three: PriceData) -> None:
    assert_causal(make_strategy(name), three, n_cuts=12)


def test_sma_trend_with_band_is_causal(three: PriceData) -> None:
    assert_causal(SmaTrend(lookback=30, band=0.02), three)


class Peeker(Strategy):
    name = "peeker"

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        tomorrow_up = prices.close.shift(-1) > prices.close
        return tomorrow_up.astype(float) / len(prices.tickers)


class PositionalPeeker(Strategy):
    """Reads the last row by position, so truncation alone wouldn't catch it."""

    name = "positional"

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        last = prices.close.iloc[-1]
        return (prices.close < last).astype(float) / len(prices.tickers)


@pytest.mark.parametrize("cls", [Peeker, PositionalPeeker])
def test_look_ahead_is_caught(cls: type[Strategy], three: PriceData) -> None:
    with pytest.raises(LookAheadError, match="change when later bars"):
        assert_causal(cls(), three)


def test_sma_trend_signal(one: PriceData) -> None:
    w = SmaTrend(lookback=20).target_weights(one)
    assert w["AAA"].iloc[:19].isna().all()
    sma = one.close["AAA"].rolling(20).mean()
    on = (one.close["AAA"] > sma).iloc[19:]
    assert ((w["AAA"].iloc[19:] == 1.0) == on).all()


def test_sma_band_trades_less(three: PriceData) -> None:
    plain = SmaTrend(lookback=20).target_weights(three)
    banded = SmaTrend(lookback=20, band=0.02).target_weights(three)
    flips = lambda w: int((w.fillna(0).diff().abs() > 0).sum().sum())  # noqa: E731
    assert flips(banded) < flips(plain)


def test_sma_trend_splits_weight(three: PriceData) -> None:
    w = SmaTrend(lookback=20).target_weights(three).dropna()
    assert set(pd.unique(w.to_numpy().ravel())) <= {0.0, 1 / 3}


@pytest.mark.parametrize(
    ("kwargs", "msg"), [({"lookback": 1}, "lookback"), ({"band": 0.6}, "band")]
)
def test_sma_bad_settings(kwargs: dict[str, float], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        SmaTrend(**kwargs)  # type: ignore[arg-type]


def test_buy_and_hold_weights(three: PriceData) -> None:
    w = BuyAndHold({"aaa": 0.6}).target_weights(three)
    assert w.iloc[0].tolist() == [0.6, 0.0, 0.0]
    with pytest.raises(ValueError, match="aren't loaded"):
        BuyAndHold({"ZZZ": 0.5}).target_weights(three)
    with pytest.raises(ValueError, match="negative"):
        BuyAndHold({"AAA": -0.1})
    with pytest.raises(ValueError, match="more than 1"):
        BuyAndHold({"AAA": 0.7, "BBB": 0.7})


def test_registry_and_describe() -> None:
    assert make_strategy("sma_trend", lookback=50).describe() == "sma_trend(band=0.0, lookback=50)"
    with pytest.raises(ValueError, match="unknown strategy"):
        make_strategy("nope")
