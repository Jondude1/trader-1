from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from trader import metrics as m


def series(values: list[float]) -> pd.Series:
    return pd.Series(values, index=pd.bdate_range("2020-01-01", periods=len(values)))


def test_drawdown_and_duration() -> None:
    eq = series([100, 120, 90, 60, 130, 125, 140])
    assert m.max_drawdown(eq) == pytest.approx(-0.5)
    assert m.max_drawdown_days(eq) == 2
    assert m.drawdown(eq).iloc[4] == 0.0
    # Starting capital above the first close counts as the first peak.
    assert m.max_drawdown(series([90, 95]), initial=100) == pytest.approx(-0.1)


def test_cagr_one_year_of_ten_percent() -> None:
    eq = series([100 * 1.1 ** ((i + 1) / 252) for i in range(252)])
    assert m.cagr(eq, initial=100) == pytest.approx(0.10, rel=1e-9)
    assert m.total_return(eq, initial=100) == pytest.approx(0.10, rel=1e-9)
    assert m.cagr(series([100, 0.0]), initial=100) == -1.0


def test_sharpe_matches_hand_calculation() -> None:
    rng = np.random.default_rng(0)
    r = pd.Series(rng.normal(0.0005, 0.01, 1000))
    expected = r.mean() / r.std(ddof=1) * math.sqrt(252)
    assert m.sharpe_ratio(r) == pytest.approx(expected)
    assert m.sharpe_ratio(r, rf=0.02) < expected
    assert m.annual_volatility(r) == pytest.approx(r.std(ddof=1) * math.sqrt(252))


def test_degenerate_inputs_are_safe() -> None:
    flat = pd.Series([0.0] * 10)
    assert m.sharpe_ratio(flat) == 0.0
    assert m.sortino_ratio(pd.Series([0.01] * 10)) == 0.0
    assert m.annual_volatility(pd.Series([0.01])) == 0.0
    assert math.isnan(m.probabilistic_sharpe_ratio(pd.Series([0.01, 0.02])))
    assert math.isnan(m.probabilistic_sharpe_ratio(flat))
    assert math.isnan(m.deflated_sharpe_ratio(pd.Series([0.01]), 10))
    assert m.calmar_ratio(series([1, 2, 3])) == 0.0


def test_sortino_ignores_upside() -> None:
    r = pd.Series([0.02, -0.01, 0.03, -0.01])
    down = math.sqrt((0.01**2 + 0.01**2) / 4)
    assert m.sortino_ratio(r) == pytest.approx(r.mean() / down * math.sqrt(252))


def test_psr_is_a_probability_that_rises_with_evidence() -> None:
    rng = np.random.default_rng(1)
    good = pd.Series(rng.normal(0.001, 0.01, 2000))
    p = m.probabilistic_sharpe_ratio(good)
    assert 0.5 < p <= 1.0
    assert m.probabilistic_sharpe_ratio(good.iloc[:100]) < p
    assert m.probabilistic_sharpe_ratio(good, benchmark_sr=5.0) < 0.01


def test_psr_known_value() -> None:
    # With normal returns PSR(0) ~ Phi(SR * sqrt(T-1) / sqrt(1 + SR^2/2)).
    rng = np.random.default_rng(3)
    r = pd.Series(rng.normal(0.0004, 0.01, 5000))
    sr = r.mean() / r.std(ddof=1)
    skew, kurt = r.skew(), r.kurt() + 3
    z = sr * math.sqrt(len(r) - 1) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr * sr)
    assert m.probabilistic_sharpe_ratio(r) == pytest.approx(0.5 * (1 + math.erf(z / math.sqrt(2))))


def test_deflated_sharpe_falls_as_trials_rise() -> None:
    rng = np.random.default_rng(2)
    r = pd.Series(rng.normal(0.0006, 0.01, 2500))
    one = m.deflated_sharpe_ratio(r, 1)
    ten = m.deflated_sharpe_ratio(r, 10)
    thousand = m.deflated_sharpe_ratio(r, 1000)
    assert one == pytest.approx(m.probabilistic_sharpe_ratio(r))
    assert one > ten > thousand
    wide = m.deflated_sharpe_ratio(r, 10, trial_sharpes=[-1.0, 0.0, 1.0, 2.0])
    narrow = m.deflated_sharpe_ratio(r, 10, trial_sharpes=[0.4, 0.5, 0.6])
    assert wide < narrow


def test_expected_max_sharpe() -> None:
    assert m.expected_max_sharpe(1, 1.0) == 0.0
    # Bailey and Lopez de Prado's example: about 2.5 standard deviations for 100 trials.
    assert m.expected_max_sharpe(100, 1.0) == pytest.approx(2.53, abs=0.02)


def test_summarize_has_the_scorecard() -> None:
    eq = series([101, 102, 99, 105])
    trades = pd.DataFrame({"notional": [100.0, 50.0]})
    weights = pd.DataFrame({"A": [1.0, 1.0, 0.0, 0.0]}, index=eq.index)
    s = m.summarize(eq, 100, trades, weights, costs_paid=1.5)
    assert s["final_equity"] == 105
    assert s["orders"] == 2
    assert s["exposure"] == 0.5
    assert s["costs_paid"] == 1.5
    assert s["start"] == "2020-01-01"
    assert s["turnover_per_year"] > 0
