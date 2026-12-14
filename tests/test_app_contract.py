"""The results file is a contract with the Android app.

``android/fixtures/bundle.json`` is a sample results file the app's tests parse
and its screenshots are drawn from. This test rebuilds the sample from
synthetic prices and checks that every field the fixture has is still produced
(and nothing new appeared unannounced), so a change on the Python side can't
silently break the app. After an intended change, rewrite the fixture with::

    python -m tests.test_app_contract
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from tests.conftest import make_bars
from trader.data import PriceData
from trader.research_log import ResearchLog
from trader.service import build_bundle
from trader.validation import DASHBOARD_FILE, Splits

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "android" / "fixtures" / "bundle.json"
BARS = {
    "SPY": make_bars(n=6800, seed=21, drift=0.0004, vol=0.011, start="1993-02-01", price=44.0),
    "TLT": make_bars(n=6800, seed=22, drift=0.0002, vol=0.008, start="1993-02-01", price=60.0),
    "GLD": make_bars(n=6800, seed=23, drift=0.0002, vol=0.010, start="1993-02-01", price=40.0),
}


def _load(tickers: list[str]) -> PriceData:
    return PriceData.from_bars({t: BARS[t] for t in tickers})


def sample_bundle(log_path: Path) -> dict[str, Any]:
    log = ResearchLog(log_path)
    log.append(
        kind="backtest",
        split="research",
        strategy="sma_trend",
        params={"band": 0.0, "lookback": 200},
        tickers=["SPY"],
        start="1993-11-17",
        end="2019-12-31",
        metrics={"sharpe": 0.65, "cagr": 0.072, "max_drawdown": -0.28},
        benchmark={"sharpe": 0.6},
        note="trend should cut drawdowns",
    )
    specs = json.loads((ROOT / DASHBOARD_FILE).read_text())["runs"]
    splits = Splits(validation_start="2015-01-01", test_start="2020-01-01")
    bundle = build_bundle(specs, _load, splits, log, "yahoo")
    bundle["generated_at"] = "2026-12-14T22:41:07+00:00"
    bundle["commit"] = "069181d"
    for run in bundle["runs"]:
        run["ran_at"] = bundle["generated_at"]
    return bundle


def _shape(value: Any, path: str = "$") -> set[str]:
    """Every key path in a JSON value; list items are merged under ``[]``."""
    out = {path}
    if isinstance(value, dict):
        for k, v in value.items():
            out |= _shape(v, f"{path}.{k}")
    elif isinstance(value, list):
        for item in value:
            out |= _shape(item, f"{path}[]")
    return out


def _dynamic(path: str) -> bool:
    # Strategy settings and chosen walk-forward settings vary by strategy.
    return any(part in path for part in (".params.", ".chosen."))


def test_fixture_matches_what_python_writes(tmp_path: Path) -> None:
    fresh = sample_bundle(tmp_path / "log.jsonl")
    committed = json.loads(FIXTURE.read_text())
    a = {p for p in _shape(fresh) if not _dynamic(p)}
    b = {p for p in _shape(committed) if not _dynamic(p)}
    assert a == b, (
        f"results file shape changed; new: {sorted(a - b)}, gone: {sorted(b - a)}. "
        "Update the Android models, then run `python -m tests.test_app_contract`."
    )
    assert fresh["schema"] == committed["schema"]


if __name__ == "__main__":  # pragma: no cover
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        data = sample_bundle(Path(tmp) / "log.jsonl")
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(data, indent=1, allow_nan=False) + "\n")
    print(f"wrote {FIXTURE} ({FIXTURE.stat().st_size // 1024} KB)", file=sys.stderr)
