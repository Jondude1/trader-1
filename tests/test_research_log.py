from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from trader.research_log import ResearchLog, _jsonable


def test_append_and_count(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "r" / "log.jsonl")
    assert log.entries() == [] and log.trial_count() == 0
    e = log.append(
        strategy="sma_trend",
        params={"lookback": 200},
        split="research",
        tickers=["SPY"],
        metrics={"sharpe": np.float64(0.8)},
    )
    assert len(e["id"]) == 10 and e["time"]
    log.append(
        strategy="sma_trend",
        params={"lookback": 200},
        split="research",
        tickers=["SPY"],
        metrics={"sharpe": 0.8},
    )  # same variant again
    log.append(
        strategy="sma_trend",
        params={"lookback": 100},
        split="train",
        tickers=["SPY"],
        metrics={"sharpe": 0.5},
    )
    log.append(
        strategy="sma_trend",
        params={"lookback": 50},
        split="research",
        tickers=["QQQ"],
        metrics={"sharpe": 0.1},
    )
    log.append(strategy="buy_and_hold", params={}, split="research", tickers=["SPY"])
    log.append(strategy="sma_trend", params={"lookback": 300}, split="test", tickers=["SPY"])
    assert log.trial_count(["SPY"]) == 2
    assert log.trial_count() == 3
    assert sorted(log.trial_sharpes(["SPY"])) == [0.5, 0.8]
    assert log.test_uses() == 1


def test_walkforward_counts_every_variant(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    log.append(
        strategy="sma_trend",
        params={"grid": {"lookback": [1, 2, 3]}},
        split="research",
        variants=[{"lookback": 1}, {"lookback": 2}, {"lookback": 3}],
        tickers=["SPY"],
        metrics={"sharpe": 0.4},
    )
    assert log.trial_count(["SPY"]) == 3
    assert log.trial_sharpes(["SPY"]) == []  # one stitched score can't stand for each variant


def test_bad_line_reported(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    p.write_text('{"a": 1}\n\nnot json\n')
    with pytest.raises(ValueError, match=r"log\.jsonl:3"):
        ResearchLog(p).entries()


def test_jsonable() -> None:
    assert _jsonable({"a": float("nan"), "b": (1, np.int64(2)), "c": Path("x")}) == {
        "a": None,
        "b": [1, 2],
        "c": "x",
    }
