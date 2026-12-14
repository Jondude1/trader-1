"""Performance and overfitting metrics.

Besides the usual return, risk and drawdown numbers, this module has the two
statistics the research plan leans on to avoid fooling yourself:

* **Probabilistic Sharpe Ratio** (Bailey and Lopez de Prado, 2012): the
  chance the true Sharpe is above a threshold, given how many days you have
  and how skewed and fat-tailed the returns are.
* **Deflated Sharpe Ratio** (Bailey and Lopez de Prado, 2014): the same,
  but the threshold is the best Sharpe you'd expect from luck alone after
  trying ``n_trials`` variants. The research log supplies the trial count.
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Any, cast

import numpy as np
import pandas as pd

TRADING_DAYS = 252
EULER_GAMMA = 0.5772156649015329
_N = NormalDist()


def _clean(returns: pd.Series) -> pd.Series:
    return pd.Series(returns, dtype=float).dropna()


def total_return(equity: pd.Series, initial: float | None = None) -> float:
    start = float(initial) if initial is not None else float(equity.iloc[0])
    return float(equity.iloc[-1]) / start - 1.0


def cagr(equity: pd.Series, initial: float | None = None, periods: int = TRADING_DAYS) -> float:
    """Compound yearly growth, counting each bar as 1/periods of a year."""
    years = len(equity) / periods
    growth = 1.0 + total_return(equity, initial)
    if years <= 0 or growth <= 0:
        return -1.0 if growth <= 0 else 0.0
    return float(growth ** (1.0 / years) - 1.0)


def annual_volatility(returns: pd.Series, periods: int = TRADING_DAYS) -> float:
    r = _clean(returns)
    if len(r) < 2:
        return 0.0
    return float(r.std(ddof=1) * math.sqrt(periods))


def sharpe_ratio(returns: pd.Series, rf: float = 0.0, periods: int = TRADING_DAYS) -> float:
    """Annualized Sharpe; ``rf`` is a yearly risk-free rate."""
    r = _clean(returns) - ((1.0 + rf) ** (1.0 / periods) - 1.0)
    sd = float(r.std(ddof=1)) if len(r) > 1 else 0.0
    if sd < 1e-15:
        return 0.0
    return float(r.mean() / sd * math.sqrt(periods))


def sortino_ratio(returns: pd.Series, rf: float = 0.0, periods: int = TRADING_DAYS) -> float:
    r = _clean(returns) - ((1.0 + rf) ** (1.0 / periods) - 1.0)
    downside = np.minimum(r.to_numpy(), 0.0)
    dd = math.sqrt(float((downside**2).mean())) if len(r) else 0.0
    if dd < 1e-15:
        return 0.0
    return float(r.mean() / dd * math.sqrt(periods))


def drawdown(equity: pd.Series, initial: float | None = None) -> pd.Series:
    """Fall from the running peak at each date (0 at a new high, -0.2 at 20% down)."""
    peak = equity.cummax()
    if initial is not None:
        peak = peak.clip(lower=float(initial))
    return (equity / peak - 1.0).rename("drawdown")


def max_drawdown(equity: pd.Series, initial: float | None = None) -> float:
    return float(drawdown(equity, initial).min())


def max_drawdown_days(equity: pd.Series, initial: float | None = None) -> int:
    """Longest run of bars spent below a previous peak."""
    underwater = (drawdown(equity, initial) < -1e-12).to_numpy()
    longest = run = 0
    for flag in underwater:
        run = run + 1 if flag else 0
        longest = max(longest, run)
    return int(longest)


def calmar_ratio(equity: pd.Series, initial: float | None = None) -> float:
    mdd = max_drawdown(equity, initial)
    return 0.0 if mdd > -1e-12 else cagr(equity, initial) / abs(mdd)


def probabilistic_sharpe_ratio(
    returns: pd.Series, benchmark_sr: float = 0.0, periods: int = TRADING_DAYS
) -> float:
    """Chance the true annualized Sharpe exceeds ``benchmark_sr`` (both annualized)."""
    r = _clean(returns)
    t = len(r)
    if t < 3:
        return float("nan")
    sd = float(r.std(ddof=1))
    if sd < 1e-15:
        return float("nan")
    sr = float(r.mean()) / sd
    sr_star = benchmark_sr / math.sqrt(periods)
    skew = float(cast(float, r.skew()))
    kurt = float(cast(float, r.kurt())) + 3.0  # pandas gives excess kurtosis
    denom = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr * sr
    if denom <= 0:
        return float("nan")
    return float(_N.cdf((sr - sr_star) * math.sqrt(t - 1) / math.sqrt(denom)))


def expected_max_sharpe(n_trials: int, trial_sr_variance: float) -> float:
    """Best per-period Sharpe expected from ``n_trials`` skill-less variants."""
    if n_trials <= 1:
        return 0.0
    a = _N.inv_cdf(1.0 - 1.0 / n_trials)
    b = _N.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(max(trial_sr_variance, 0.0)) * ((1 - EULER_GAMMA) * a + EULER_GAMMA * b)


def deflated_sharpe_ratio(
    returns: pd.Series,
    n_trials: int,
    trial_sharpes: list[float] | None = None,
    periods: int = TRADING_DAYS,
) -> float:
    """Chance the strategy has real skill after allowing for ``n_trials`` attempts.

    ``trial_sharpes`` are the annualized Sharpes of every variant tried; their
    spread sets how lucky the best one could get. Without them, the spread a
    zero-skill strategy would show over this many days is used.
    """
    r = _clean(returns)
    t = len(r)
    if t < 3:
        return float("nan")
    if trial_sharpes is not None and len(trial_sharpes) >= 2:
        per_period = np.asarray(trial_sharpes, dtype=float) / math.sqrt(periods)
        var = float(np.var(per_period, ddof=1))
    else:
        var = 1.0 / (t - 1)
    sr0 = expected_max_sharpe(max(int(n_trials), 1), var) * math.sqrt(periods)
    return probabilistic_sharpe_ratio(r, benchmark_sr=sr0, periods=periods)


def summarize(
    equity: pd.Series,
    initial: float,
    trades: pd.DataFrame | None = None,
    weights: pd.DataFrame | None = None,
    costs_paid: float | None = None,
    rf: float = 0.0,
) -> dict[str, Any]:
    """The standard scorecard for one run."""
    prev = equity.shift(1)
    prev.iloc[0] = initial
    returns = equity / prev - 1.0
    years = len(equity) / TRADING_DAYS
    out: dict[str, Any] = {
        "start": str(pd.Timestamp(equity.index[0]).date()),
        "end": str(pd.Timestamp(equity.index[-1]).date()),
        "years": round(years, 2),
        "final_equity": float(equity.iloc[-1]),
        "total_return": total_return(equity, initial),
        "cagr": cagr(equity, initial),
        "volatility": annual_volatility(returns),
        "sharpe": sharpe_ratio(returns, rf),
        "sortino": sortino_ratio(returns, rf),
        "max_drawdown": max_drawdown(equity, initial),
        "max_drawdown_days": max_drawdown_days(equity, initial),
        "calmar": calmar_ratio(equity, initial),
        "psr": probabilistic_sharpe_ratio(returns),
    }
    if weights is not None:
        out["exposure"] = float(weights.abs().sum(axis=1).mean())
    if trades is not None:
        out["orders"] = len(trades)
        traded = float(trades["notional"].sum()) if len(trades) else 0.0
        avg_equity = float(equity.mean())
        out["turnover_per_year"] = traded / avg_equity / years if years > 0 else 0.0
    if costs_paid is not None:
        out["costs_paid"] = float(costs_paid)
    return out
