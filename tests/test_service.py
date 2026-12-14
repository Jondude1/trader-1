from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.conftest import make_bars
from trader.data import PriceData
from trader.research_log import ResearchLog
from trader.service import (
    MAX_VARIANTS,
    SCHEMA_VERSION,
    RequestError,
    RunLock,
    RunRequest,
    build_bundle,
    downsample,
    log_summary,
    run_request,
    selfcheck,
    strategy_catalog,
)
from trader.validation import Splits

BARS = {
    "SPY": make_bars(n=2600, seed=11),
    "TLT": make_bars(n=2600, seed=12, drift=0.0),
}
SPLITS = Splits(validation_start="2016-01-01", test_start="2018-01-01")


def load(tickers: list[str]) -> PriceData:
    return PriceData.from_bars({t: BARS[t] for t in tickers})


def req(**overrides: Any) -> RunRequest:
    data: dict[str, Any] = {"tickers": ["SPY"], "strategy": "sma_trend", "params": {}}
    data.update(overrides)
    return RunRequest.from_dict(data)


def test_catalog_lists_runnable_strategies_with_defaults() -> None:
    names = {s["name"]: s for s in strategy_catalog()}
    assert "buy_and_hold" not in names
    params = {p["name"]: p["default"] for p in names["sma_trend"]["params"]}
    assert params == {"lookback": 200, "band": 0.0}
    assert names["sma_trend"]["summary"]


def test_request_defaults_and_cleanup() -> None:
    r = req(tickers=[" spy", "SPY", "tlt"], params={"lookback": 100}, note="  idea  ")
    assert r.tickers == ("SPY", "TLT")
    assert r.split == "research" and r.kind == "backtest"
    assert r.costs.half_spread_bps == 1.0 and r.costs.slippage_bps == 2.0
    assert r.note == "idea"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tickers": []}, "at least one ticker"),
        ({"tickers": "SPY"}, "at least one ticker"),
        ({"tickers": ["SPY; rm"]}, "not a ticker"),
        ({"tickers": [f"T{i}" for i in range(11)]}, "at most 10"),
        ({"strategy": "buy_and_hold"}, "strategy must be"),
        ({"split": "test"}, "test period is locked"),
        ({"split": "all"}, "test period is locked"),
        ({"kind": "live"}, "kind must be"),
        ({"params": [1]}, "params must be"),
        ({"params": {"lookback": True}}, "number or text"),
        ({"params": {"lookback": float("inf")}}, "finite"),
        ({"params": {"lookback": [1]}}, "short text"),
        ({"half_spread_bps": -1}, "between"),
        ({"capital": "lots"}, "must be a number"),
        ({"start": "not a date"}, "date like"),
        ({"metric": "luck"}, "metric must be"),
        ({"note": "x" * 501}, "500"),
        ({"title": 5}, "80"),
        ({"kind": "walkforward"}, "needs a grid"),
        ({"kind": "walkforward", "grid": {"lookback": []}}, "list of values"),
        (
            {"kind": "walkforward", "grid": {"lookback": list(range(2, 60)), "band": [0, 0.01]}},
            str(MAX_VARIANTS),
        ),
    ],
)
def test_bad_requests_are_explained(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(RequestError, match=message):
        req(**overrides)


def test_request_must_be_an_object() -> None:
    with pytest.raises(RequestError, match="JSON object"):
        RunRequest.from_dict([])  # type: ignore[arg-type]


def test_backtest_run_shape_and_logging(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    run = run_request(
        req(params={"lookback": 100}, note="trend cuts drawdowns"), load, SPLITS, log, "csv"
    )
    assert run["kind"] == "backtest" and run["logged"] is True
    assert run["title"] == "sma_trend lookback=100 on SPY"
    assert set(run["columns"]) == {"strategy", "strategy_2x", "buy_and_hold"}
    s = run["columns"]["strategy"]
    assert s["end"] < SPLITS.test_start  # never reaches the locked period
    assert s["trials"] == 1 and 0 <= s["dsr"] <= 1
    assert run["verdict"][0].startswith("At double costs")
    curve = run["curve"]
    assert len(curve["dates"]) == len(curve["strategy"]) == len(curve["buy_and_hold"])
    assert curve["dates"][-1] == s["end"]
    assert run["windows"] == []
    entry = log.entries()[0]
    assert entry["id"] == run["id"] and entry["via"] == "app"
    assert entry["note"] == "trend cuts drawdowns" and entry["split"] == "research"
    json.dumps(run, allow_nan=False)  # strictly valid JSON for the app


def test_period_narrowing_and_validation_split(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    run = run_request(
        req(split="validation", end="2030-01-01"), load, SPLITS, log, "csv", record=False
    )
    s = run["columns"]["strategy"]
    assert s["start"] >= SPLITS.validation_start and s["end"] < SPLITS.test_start
    assert log.entries() == [] and run["logged"] is False
    narrowed = run_request(
        req(start="2012-01-01", end="2014-01-01"), load, SPLITS, log, "csv", record=False
    )
    assert narrowed["columns"]["strategy"]["start"] >= "2012-01-01"
    assert narrowed["columns"]["strategy"]["end"] <= "2014-01-01"
    with pytest.raises(RequestError, match="before the end"):
        run_request(req(start="2015-01-01", end="2014-01-01"), load, SPLITS, log, "csv")


def test_unknown_setting_is_a_request_error(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    with pytest.raises(RequestError, match="bad setting"):
        run_request(req(params={"speed": 3}), load, SPLITS, log, "csv")
    with pytest.raises(RequestError, match="bad setting"):
        run_request(req(params={"lookback": 1}), load, SPLITS, log, "csv")
    assert log.entries() == []


def test_walkforward_run(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    run = run_request(
        req(kind="walkforward", grid={"lookback": [50, 100]}, train_years=3, test_years=1),
        load,
        SPLITS,
        log,
        "csv",
    )
    assert run["params"] == {"grid": {"lookback": [50, 100]}}
    assert run["windows"] and set(run["windows"][0]) == {
        "train_start",
        "train_end",
        "test_start",
        "test_end",
        "chosen",
        "train_score",
    }
    assert run["columns"]["strategy"]["trials"] == 2
    assert log.entries()[0]["variants"] == [{"lookback": 50}, {"lookback": 100}]
    with pytest.raises(RequestError, match="need at least"):
        run_request(
            req(kind="walkforward", grid={"lookback": [50]}, train_years=20),
            load,
            SPLITS,
            log,
            "csv",
        )


def test_downsample_keeps_last_day_and_troughs() -> None:
    idx = pd.bdate_range("2000-01-03", periods=5000)
    a = pd.Series(range(1, 5001), index=idx, dtype=float)
    a.iloc[3333] = 1.0  # a one-day crash that striding would skip
    frame = pd.DataFrame({"a": a, "b": a * 2})
    small = downsample(frame, limit=500)
    assert len(small) <= 500
    assert small.index[-1] == idx[-1] and idx[3333] in small.index
    assert downsample(frame.iloc[:10], limit=500).equals(frame.iloc[:10])


def test_selfcheck_passes_on_good_data() -> None:
    check = selfcheck(load(["SPY", "TLT"]))
    assert check["ok"] is True and check["max_difference"] < 1e-9
    assert {c["name"] for c in check["strategies"]} >= {"sma_trend", "buy_and_hold"}


def test_bundle(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    log.append(kind="backtest", split="research", strategy="sma_trend", params={"lookback": 9})
    specs = [
        {"title": "Trend on SPY", "tickers": ["SPY"], "params": {"lookback": 100}},
        {"kind": "walkforward", "tickers": ["SPY", "TLT"], "grid": {"lookback": [50, 100]}},
    ]
    bundle = build_bundle(specs, load, SPLITS, log, "csv")
    assert bundle["schema"] == SCHEMA_VERSION
    assert bundle["selfcheck"]["ok"] is True
    assert bundle["data"]["tickers"] == ["SPY", "TLT"]
    assert bundle["runs"][0]["title"] == "Trend on SPY"
    assert all(r["logged"] is False for r in bundle["runs"])
    assert len(log.entries()) == 1  # publishing never adds to the log
    assert bundle["log"]["runs"] == 1 and bundle["log"]["recent"][0]["via"] == "terminal"
    text = json.dumps(bundle, allow_nan=False)
    assert "NaN" not in text and not math.isnan(bundle["runs"][0]["columns"]["strategy"]["psr"])
    assert build_bundle([], load, SPLITS, log, "csv")["selfcheck"] is None


def test_log_summary_newest_first(tmp_path: Path) -> None:
    log = ResearchLog(tmp_path / "log.jsonl")
    for n in range(3):
        log.append(kind="backtest", split="research", strategy="sma_trend", params={"n": n})
    log.append(kind="backtest", split="test", strategy="sma_trend", params={"n": 0})
    summary = log_summary(log, recent=2)
    assert summary["runs"] == 4 and summary["variants"] == 3 and summary["test_uses"] == 1
    assert [r["split"] for r in summary["recent"]] == ["test", "research"]


def test_run_lock_times_out_cleanly() -> None:
    class Busy:
        def acquire(self, timeout: float) -> bool:
            return False

    lock = RunLock()
    with lock:
        pass  # a free lock is taken and given back
    lock._lock = Busy()  # type: ignore[assignment]
    with pytest.raises(RequestError, match="another run"), lock:
        pass
