from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pandas as pd
import pytest

from trader.costs import CostModel
from trader.data import PriceData
from trader.strategies import SmaTrend, Strategy, assert_causal
from trader.validation import (
    Splits,
    StitchedStrategy,
    expand_grid,
    load_splits,
    save_splits,
    walk_forward,
)


def test_splits_bounds_do_not_overlap() -> None:
    s = Splits("2015-01-01", "2020-01-01")
    tr = s.bounds("train")
    va = s.bounds("validation")
    te = s.bounds("test")
    assert tr == (None, pd.Timestamp("2014-12-31"))
    assert va == (pd.Timestamp("2015-01-01"), pd.Timestamp("2019-12-31"))
    assert te == (pd.Timestamp("2020-01-01"), None)
    assert s.bounds("research") == (None, pd.Timestamp("2019-12-31"))
    assert s.bounds("all") == (None, None)
    with pytest.raises(ValueError, match="unknown split"):
        s.bounds("other")
    with pytest.raises(ValueError, match="before"):
        Splits("2020-01-01", "2015-01-01")


def test_splits_from_fractions_and_file(tmp_path: Path, long_one: PriceData) -> None:
    s = Splits.from_fractions(long_one.dates)
    n = len(long_one.dates)
    assert s.test_start == str(long_one.dates[int(n * 0.8)].date())
    assert s.validation_start == str(long_one.dates[int(n * 0.6)].date())
    path = tmp_path / "splits.json"
    assert load_splits(path) is None
    save_splits(s, path)
    assert json.loads(path.read_text())["test_start"] == s.test_start
    assert load_splits(path) == s
    with pytest.raises(ValueError, match="fractions"):
        Splits.from_fractions(long_one.dates, 0.6, 0.5)


def test_expand_grid() -> None:
    assert expand_grid({}) == [{}]
    g = expand_grid({"a": [1, 2], "b": ["x"]})
    assert g == [{"a": 1, "b": "x"}, {"a": 2, "b": "x"}]


class Recorder(SmaTrend):
    """SMA trend that remembers the last date it was shown."""

    seen: ClassVar[list[pd.Timestamp]] = []

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        Recorder.seen.append(prices.dates[-1])
        return super().target_weights(prices)


def test_walk_forward_only_picks_on_past_data(long_one: PriceData) -> None:
    Recorder.seen = []
    wf = walk_forward(
        long_one,
        Recorder,
        {"lookback": [20, 50, 100]},
        train_days=500,
        test_days=250,
        costs=CostModel(),
    )
    w = wf.windows
    assert wf.n_variants == 3
    assert len(w) == (len(long_one.dates) - 500 + 249) // 250
    for _, row in w.iterrows():
        assert row["train_end"] < row["test_start"]
    # windows tile the out-of-sample span with no gaps or overlaps
    starts = pd.to_datetime(w["test_start"])
    ends = pd.to_datetime(w["test_end"])
    dates = long_one.dates
    for prev_end, nxt_start in zip(ends[:-1], starts[1:], strict=True):
        assert dates[dates.get_loc(prev_end) + 1] == nxt_start
    res = wf.result
    assert res.equity.index[0] == starts.iloc[0]
    assert res.equity.index[-1] == ends.iloc[-1]


def test_walk_forward_matches_fixed_choice_when_grid_has_one(long_one: PriceData) -> None:
    from trader.engine import run_backtest

    wf = walk_forward(
        long_one, SmaTrend, {"lookback": [50]}, train_days=400, test_days=300, costs=CostModel()
    )
    direct = run_backtest(
        long_one, SmaTrend(lookback=50), costs=CostModel(), start=wf.result.start, end=wf.result.end
    )
    pd.testing.assert_series_equal(wf.result.equity, direct.equity)


def test_stitched_strategy_is_causal(long_one: PriceData) -> None:
    d = long_one.dates
    stitched = StitchedStrategy(
        [
            (d[299], d[999], SmaTrend(lookback=20)),
            (d[999], d[-1], SmaTrend(lookback=100)),
        ]
    )
    assert_causal(stitched, long_one)
    w = stitched.target_weights(long_one)
    assert w.loc[: d[298]].isna().all().all()
    pd.testing.assert_series_equal(
        w.loc[d[999] :, "AAA"],
        SmaTrend(lookback=100).target_weights(long_one).loc[d[999] :, "AAA"],
    )


def test_walk_forward_rejects_bad_setup(one: PriceData) -> None:
    with pytest.raises(ValueError, match="at least"):
        walk_forward(one, SmaTrend, {"lookback": [20]}, train_days=10)
    with pytest.raises(ValueError, match="one window"):
        walk_forward(one, SmaTrend, {"lookback": [20]}, train_days=500, test_days=200)


def test_walk_forward_handles_nan_scores(long_one: PriceData) -> None:
    class Flat(Strategy):
        name = "flat"

        def __init__(self, x: int = 0) -> None:
            super().__init__(x=x)

        def target_weights(self, prices: PriceData) -> pd.DataFrame:
            return pd.DataFrame(0.0, index=prices.dates, columns=prices.tickers)

    wf = walk_forward(long_one, Flat, {"x": [1, 2]}, train_days=500, test_days=1000, metric="psr")
    assert len(wf.windows) == 3
