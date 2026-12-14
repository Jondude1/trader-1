from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from trader.costs import ZERO_COST, CostModel
from trader.data import PriceData
from trader.engine import BacktestError, buy_and_hold_reference, check_weights, run_backtest
from trader.strategies import BuyAndHold, SmaTrend, Strategy


class Fixed(Strategy):
    """Returns a weight table given to it, for testing the engine."""

    name = "fixed"

    def __init__(self, table: pd.DataFrame) -> None:
        super().__init__()
        self.table = table

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        return self.table.reindex(prices.dates)


# --- The stage 0 gate: the harness reproduces buy-and-hold exactly -------------------------


def test_buy_and_hold_zero_cost_is_exact_price_ratio(one: PriceData) -> None:
    res = run_backtest(one, BuyAndHold(), costs=ZERO_COST, initial_capital=10_000)
    first_open = one.open["AAA"].iloc[1]  # first bar can't trade: no earlier close
    expected = 10_000 * one.close["AAA"].iloc[1:] / first_open
    np.testing.assert_allclose(res.equity.to_numpy(), expected.to_numpy(), rtol=1e-13)
    assert len(res.trades) == 1


@pytest.mark.parametrize(
    "costs",
    [ZERO_COST, CostModel(), CostModel(5, 10, 2, 1.0), CostModel(0, 0, 0, 25.0)],
)
@pytest.mark.parametrize("start", [None, "2010-06-01", "2011-03-15"])
def test_engine_matches_closed_form_buy_and_hold(
    three: PriceData, costs: CostModel, start: str | None
) -> None:
    res = run_backtest(three, BuyAndHold(), costs=costs, start=start)
    ref = buy_and_hold_reference(three, costs=costs, start=start)
    pd.testing.assert_index_equal(res.equity.index, ref.index)
    np.testing.assert_allclose(res.equity.to_numpy(), ref.to_numpy(), rtol=1e-11)
    assert len(res.trades) == 3  # one buy per ticker, never again


def test_buy_and_hold_custom_weights_match_reference(three: PriceData) -> None:
    w = {"AAA": 0.5, "BBB": 0.2}
    res = run_backtest(three, BuyAndHold(w), costs=CostModel(2, 3))
    ref = buy_and_hold_reference(three, weights=w, costs=CostModel(2, 3))
    np.testing.assert_allclose(res.equity.to_numpy(), ref.to_numpy(), rtol=1e-11)
    assert res.cash.iloc[-1] == pytest.approx(ref.iloc[-1] - (res.positions.iloc[-1].sum()))


def test_buy_and_hold_pays_cost_once(one: PriceData) -> None:
    free = run_backtest(one, BuyAndHold(), costs=ZERO_COST)
    paid = run_backtest(one, BuyAndHold(), costs=CostModel(10, 10))
    assert paid.daily_costs.sum() == pytest.approx(paid.trades["cost"].sum())
    ratio = paid.equity / free.equity
    assert ratio.iloc[-1] == pytest.approx(1 / (1 + 0.002), rel=1e-12)
    np.testing.assert_allclose(ratio, ratio.iloc[0], rtol=1e-12)


# --- Timing and look-ahead ------------------------------------------------------------------


def test_signal_trades_at_next_open(one: PriceData) -> None:
    table = pd.DataFrame({"AAA": 0.0}, index=one.dates)
    signal_day = one.dates[100]
    table.loc[signal_day:, "AAA"] = 1.0
    res = run_backtest(one, Fixed(table), costs=ZERO_COST)
    first = res.trades.iloc[0]
    assert first["date"] == one.dates[101]
    assert first["price"] == pytest.approx(one.open["AAA"].iloc[101])
    assert (res.positions.loc[: one.dates[100], "AAA"] == 0).all()


def test_future_prices_cannot_change_past_equity(three: PriceData) -> None:
    cut = three.dates[400]
    base = run_backtest(three, SmaTrend(lookback=50), costs=CostModel())
    factor = pd.Series(np.where(three.dates <= cut, 1.0, 3.0), index=three.dates)
    bumped = PriceData(
        open=three.open.mul(factor, axis=0),
        high=three.high.mul(factor, axis=0),
        low=three.low.mul(factor, axis=0),
        close=three.close.mul(factor, axis=0),
        volume=three.volume,
    )
    after = run_backtest(bumped, SmaTrend(lookback=50), costs=CostModel())
    pd.testing.assert_series_equal(base.equity.loc[:cut], after.equity.loc[:cut])


def test_warmup_history_before_start_is_used_but_not_traded(one: PriceData) -> None:
    start = one.dates[300]
    res = run_backtest(one, SmaTrend(lookback=200), costs=ZERO_COST, start=start)
    assert res.equity.index[0] == start
    assert res.trades.empty or res.trades["date"].min() >= start


# --- Costs, cash, limits ---------------------------------------------------------------------


def test_double_costs_never_help(three: PriceData) -> None:
    s = SmaTrend(lookback=20)
    one_x = run_backtest(three, s, costs=CostModel())
    two_x = run_backtest(three, s, costs=CostModel().scaled(2))
    assert two_x.equity.iloc[-1] < one_x.equity.iloc[-1]
    assert two_x.daily_costs.sum() > one_x.daily_costs.sum()


def test_cash_never_negative_and_equity_adds_up(three: PriceData) -> None:
    res = run_backtest(three, SmaTrend(lookback=10), costs=CostModel(5, 5, 5, 2.0))
    assert (res.cash >= -1e-6).all()
    np.testing.assert_allclose(res.equity, res.cash + res.positions.sum(axis=1), rtol=1e-12)
    assert (res.weights.sum(axis=1) <= 1 + 1e-9).all()


def test_cash_rate_accrues_on_idle_cash(one: PriceData) -> None:
    flat = Fixed(pd.DataFrame({"AAA": 0.0}, index=one.dates))
    res = run_backtest(one, flat, cash_rate=0.05, initial_capital=1000)
    years = len(res.equity) / 252
    assert res.equity.iloc[-1] == pytest.approx(1000 * 1.05**years, rel=1e-9)


def test_unchanged_target_does_not_rebalance(three: PriceData) -> None:
    table = pd.DataFrame(1 / 3, index=three.dates, columns=three.tickers)
    res = run_backtest(three, Fixed(table))
    assert len(res.trades) == 3
    table.iloc[300:] = [[0.5, 0.5, 0.0]]
    res = run_backtest(three, Fixed(table))
    assert set(res.trades["date"]) == {three.dates[1], three.dates[301]}
    sold = res.trades[(res.trades["date"] == three.dates[301]) & (res.trades["ticker"] == "CCC")]
    assert sold["side"].item() == "sell"


@pytest.mark.parametrize(
    ("row", "msg"),
    [([0.7, 0.7, 0.0], "gross"), ([-0.1, 0.5, 0.0], "short"), ([np.inf, 0, 0], "infinite")],
)
def test_bad_weights_rejected(three: PriceData, row: list[float], msg: str) -> None:
    table = pd.DataFrame([row] * len(three.dates), index=three.dates, columns=three.tickers)
    with pytest.raises(BacktestError, match=msg):
        run_backtest(three, Fixed(table))


def test_shorts_allowed_when_switched_on(three: PriceData) -> None:
    table = pd.DataFrame(
        [[-0.3, 0.3, 0.0]] * len(three.dates), index=three.dates, columns=three.tickers
    )
    res = run_backtest(three, Fixed(table), allow_short=True)
    assert res.positions["AAA"].iloc[-1] < 0


def test_check_weights_fills_missing() -> None:
    w = pd.DataFrame({"A": [np.nan, 0.5]})
    assert check_weights(w, 1.0, False)["A"].tolist() == [0.0, 0.5]


@pytest.mark.parametrize(
    ("kwargs", "msg"),
    [
        ({"start": "2030-01-01"}, "no trading days"),
        ({"end": "2010-01-04"}, "at least one bar"),
        ({"initial_capital": 0}, "initial_capital"),
        ({"max_gross": 0}, "max_gross"),
    ],
)
def test_bad_setup_rejected(one: PriceData, kwargs: dict[str, object], msg: str) -> None:
    with pytest.raises(BacktestError, match=msg):
        run_backtest(one, BuyAndHold(), **kwargs)  # type: ignore[arg-type]


def test_costs_bigger_than_account_rejected(one: PriceData) -> None:
    with pytest.raises(BacktestError, match="costs exceed"):
        run_backtest(one, BuyAndHold(), costs=CostModel(fee_per_order=1e9))


def test_non_dataframe_weights_rejected(one: PriceData) -> None:
    class Bad(Strategy):
        def target_weights(self, prices: PriceData) -> pd.DataFrame:
            return [1.0]  # type: ignore[return-value]

    with pytest.raises(BacktestError, match="DataFrame"):
        run_backtest(one, Bad())


def test_result_properties(one: PriceData) -> None:
    res = run_backtest(one, BuyAndHold(), initial_capital=500)
    assert res.start == one.dates[1] and res.end == one.dates[-1]
    assert res.returns.iloc[0] == pytest.approx(res.equity.iloc[0] / 500 - 1)
    np.testing.assert_allclose((1 + res.returns).prod(), res.equity.iloc[-1] / 500)
