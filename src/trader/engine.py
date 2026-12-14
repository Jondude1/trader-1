"""The backtest engine.

Timing rule, enforced here and not left to strategies: a strategy's target
weights for day *t* may use anything known at the close of day *t*, and they
are traded at the **open of day t+1**. The engine never lets a weight trade
on the bar that produced it.

The simulation holds real share counts and cash. On a day whose target
differs from the last one traded, it rebalances at the open, pays costs from
:class:`~trader.costs.CostModel`, and marks the portfolio to the close. When
the target is unchanged, positions are left to drift (no daily rebalancing),
so buy-and-hold trades exactly once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

import numpy as np
import pandas as pd

from trader.costs import CostModel
from trader.data import DateLike, PriceData
from trader.strategies.base import Strategy

TRADING_DAYS = 252
_FIXED_POINT_ITERS = 50


class BacktestError(ValueError):
    """Raised for an invalid backtest setup or invalid strategy output."""


@dataclass
class BacktestResult:
    """Everything a run produced, indexed by the evaluation dates."""

    name: str
    params: dict[str, Any]
    costs: CostModel
    initial_capital: float
    equity: pd.Series
    cash: pd.Series
    positions: pd.DataFrame  # dollar value per ticker at the close
    weights: pd.DataFrame  # position value / equity at the close
    trades: pd.DataFrame  # one row per order
    daily_costs: pd.Series
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def returns(self) -> pd.Series:
        """Daily returns, the first day measured from the starting capital."""
        prev = self.equity.shift(1)
        prev.iloc[0] = self.initial_capital
        return (self.equity / prev - 1.0).rename("returns")

    @property
    def start(self) -> pd.Timestamp:
        return cast(pd.Timestamp, self.equity.index[0])

    @property
    def end(self) -> pd.Timestamp:
        return cast(pd.Timestamp, self.equity.index[-1])


def _evaluation_dates(prices: PriceData, start: DateLike, end: DateLike) -> pd.DatetimeIndex:
    dates = prices.dates
    mask = np.ones(len(dates), dtype=bool)
    if start is not None:
        mask &= dates >= pd.Timestamp(start)
    if end is not None:
        mask &= dates <= pd.Timestamp(end)
    eval_dates = dates[mask]
    if len(eval_dates) == 0:
        raise BacktestError("no trading days between start and end")
    if eval_dates[0] == dates[0]:
        # The first bar has no earlier close to decide from, so it can't trade.
        eval_dates = eval_dates[1:]
    if len(eval_dates) == 0:
        raise BacktestError("need at least one bar before the first trading day")
    return pd.DatetimeIndex(eval_dates)


def check_weights(weights: pd.DataFrame, max_gross: float, allow_short: bool) -> pd.DataFrame:
    """Validate strategy output and return it with missing values set to 0."""
    w = weights.astype(float).fillna(0.0)
    arr = w.to_numpy()
    if not np.isfinite(arr).all():
        raise BacktestError("strategy weights contain infinite values")
    if not allow_short and (arr < -1e-12).any():
        raise BacktestError("strategy returned negative (short) weights; shorting is off")
    gross = np.abs(arr).sum(axis=1)
    if (gross > max_gross + 1e-9).any():
        worst = float(gross.max())
        raise BacktestError(
            f"strategy asked for {worst:.3f}x gross exposure; the limit is {max_gross}x"
        )
    return w


def run_backtest(
    prices: PriceData,
    strategy: Strategy,
    costs: CostModel | None = None,
    start: DateLike = None,
    end: DateLike = None,
    initial_capital: float = 100_000.0,
    cash_rate: float = 0.0,
    max_gross: float = 1.0,
    allow_short: bool = False,
    min_trade_value: float = 0.01,
) -> BacktestResult:
    """Run ``strategy`` over ``prices`` between ``start`` and ``end`` (inclusive).

    Bars before ``start`` are used only as history for the strategy's
    signals (warm-up). ``cash_rate`` is the yearly interest earned on idle
    cash, accrued daily.
    """
    costs = costs if costs is not None else CostModel()
    if initial_capital <= 0:
        raise BacktestError("initial_capital must be above zero")
    if max_gross <= 0:
        raise BacktestError("max_gross must be above zero")

    eval_dates = _evaluation_dates(prices, start, end)
    raw = strategy.target_weights(prices)
    if not isinstance(raw, pd.DataFrame):
        raise BacktestError("target_weights must return a DataFrame")
    raw = raw.reindex(index=prices.dates, columns=prices.tickers)
    weights = check_weights(raw, max_gross=max_gross, allow_short=allow_short)

    # Shift by one bar: the weight decided at close t trades at open t+1.
    decided = weights.shift(1)

    tickers = prices.tickers
    n = len(tickers)
    opens = prices.open.loc[eval_dates, tickers].to_numpy()
    closes = prices.close.loc[eval_dates, tickers].to_numpy()
    targets = decided.loc[eval_dates, tickers].to_numpy()

    shares = np.zeros(n)
    cash = float(initial_capital)
    last_target: np.ndarray | None = None
    daily_cash_growth = (1.0 + cash_rate) ** (1.0 / TRADING_DAYS) - 1.0

    equity = np.empty(len(eval_dates))
    cash_hist = np.empty(len(eval_dates))
    pos_hist = np.empty((len(eval_dates), n))
    cost_hist = np.zeros(len(eval_dates))
    trade_rows: list[dict[str, Any]] = []

    for i, day in enumerate(eval_dates):
        target = np.nan_to_num(targets[i], nan=0.0)
        if last_target is None or not np.allclose(target, last_target, rtol=0.0, atol=1e-12):
            p_open = opens[i]
            value = cash + float(shares @ p_open)
            net = value
            new_shares = shares
            cost = 0.0
            for _ in range(_FIXED_POINT_ITERS):
                new_shares = target * net / p_open
                delta = (new_shares - shares) * p_open
                traded = np.abs(delta) >= min_trade_value
                new_shares = np.where(traded, new_shares, shares)
                notional = float(np.abs(new_shares - shares) @ p_open)
                cost = costs.cost(notional, int(traded.sum()))
                new_net = value - cost
                if abs(new_net - net) <= 1e-12 * max(1.0, abs(value)):
                    net = new_net
                    break
                net = new_net
            if value - cost <= 0:
                raise BacktestError(f"{day.date()}: trading costs exceed the account value")
            for j in np.flatnonzero(new_shares != shares):
                d_sh = float(new_shares[j] - shares[j])
                notional_j = abs(d_sh) * float(p_open[j])
                trade_rows.append(
                    {
                        "date": day,
                        "ticker": tickers[j],
                        "side": "buy" if d_sh > 0 else "sell",
                        "shares": d_sh,
                        "price": float(p_open[j]),
                        "notional": notional_j,
                        "cost": costs.cost(notional_j, 1),
                    }
                )
            cash = cash - float((new_shares - shares) @ p_open) - cost
            if abs(cash) < 1e-9 * max(1.0, value):
                cash = 0.0
            shares = new_shares
            cost_hist[i] = cost
            last_target = target
        if cash > 0:
            cash *= 1.0 + daily_cash_growth
        pos = shares * closes[i]
        pos_hist[i] = pos
        cash_hist[i] = cash
        equity[i] = cash + pos.sum()

    eq = pd.Series(equity, index=eval_dates, name="equity")
    positions = pd.DataFrame(pos_hist, index=eval_dates, columns=tickers)
    trades = pd.DataFrame(
        trade_rows, columns=["date", "ticker", "side", "shares", "price", "notional", "cost"]
    )
    return BacktestResult(
        name=strategy.name,
        params=dict(strategy.params),
        costs=costs,
        initial_capital=float(initial_capital),
        equity=eq,
        cash=pd.Series(cash_hist, index=eval_dates, name="cash"),
        positions=positions,
        weights=positions.div(eq, axis=0),
        trades=trades,
        daily_costs=pd.Series(cost_hist, index=eval_dates, name="costs"),
        meta={"tickers": tickers, "cash_rate": cash_rate, "max_gross": max_gross},
    )


def buy_and_hold_reference(
    prices: PriceData,
    weights: dict[str, float] | None = None,
    costs: CostModel | None = None,
    start: DateLike = None,
    end: DateLike = None,
    initial_capital: float = 100_000.0,
) -> pd.Series:
    """Buy-and-hold equity computed in closed form, independent of the engine.

    Buys at the open of the first evaluation day and holds, with any
    unallocated share left in cash (earning nothing). The test suite
    checks that the engine reproduces this exactly; that is the stage 0 gate.
    """
    costs = costs if costs is not None else CostModel()
    eval_dates = _evaluation_dates(prices, start, end)
    tickers = prices.tickers
    if weights is None:
        w = np.full(len(tickers), 1.0 / len(tickers))
    else:
        w = np.array([weights.get(t, 0.0) for t in tickers], dtype=float)
    n_orders = int((w > 0).sum())
    invested = (initial_capital - costs.fee_per_order * n_orders) / (1.0 + costs.rate * w.sum())
    first_open = prices.open.loc[eval_dates[0], tickers].to_numpy()
    shares = w * invested / first_open
    # Whatever isn't invested stays in cash (none when the weights add up to 1).
    cash = invested * (1.0 - w.sum())
    closes = prices.close.loc[eval_dates, tickers].to_numpy()
    return pd.Series(closes @ shares + cash, index=eval_dates, name="equity")
