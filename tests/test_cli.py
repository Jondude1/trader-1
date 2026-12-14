from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.conftest import make_bars
from trader import cli
from trader.data import write_bars_csv


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    write_bars_csv(make_bars(n=2600, seed=11), tmp_path / "data" / "SPY.csv")
    write_bars_csv(make_bars(n=2600, seed=12, drift=0.0), tmp_path / "data" / "TLT.csv")
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = cli.main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


BASE = ("--tickers", "SPY", "--source", "csv")


def test_backtest_locks_splits_and_logs(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys,
        "backtest",
        *BASE,
        "--param",
        "lookback=100",
        "--note",
        "trend should cut drawdowns",
        "--out",
        "runs/a",
    )
    assert code == 0
    assert "Locked the split dates" in out
    assert "buy-and-hold" in out and "@2x costs" in out
    assert "Max drawdown" in out and "Sharpe > 0 after all tries" in out
    assert (workdir / "research" / "splits.json").exists()
    entries = [json.loads(x) for x in (workdir / "research/log.jsonl").read_text().splitlines()]
    assert entries[0]["params"] == {"band": 0.0, "lookback": 100}
    assert entries[0]["split"] == "research" and entries[0]["note"].startswith("trend")
    summary = json.loads((workdir / "runs/a/summary.json").read_text())
    assert set(summary) == {"strategy", "strategy_2x", "buy_and_hold"}
    header = (workdir / "runs/a/equity.csv").read_text().splitlines()[0]
    assert header == "date,strategy,strategy_2x,buy_and_hold"
    # second run: split file reused, trial count grows
    code, out, _ = run(capsys, "backtest", *BASE, "--param", "lookback=50")
    assert "Locked the split dates" not in out
    assert "2 variant(s)" in out


def test_test_period_needs_final(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "backtest", *BASE, "--split", "test")
    assert code == 2 and "locked test period" in err
    code, _, err = run(capsys, "backtest", *BASE, "--split", "all")
    assert code == 2
    code, _, err = run(capsys, "backtest", *BASE, "--end", "2030-01-01", "--split", "research")
    assert code == 0  # --end can't stretch past the split
    code, out, _ = run(capsys, "backtest", *BASE, "--split", "test", "--final")
    assert code == 0 and "[test period]" in out and "WARNING" not in out
    code, out, _ = run(capsys, "backtest", *BASE, "--split", "test", "--final")
    assert "already been looked at 1 time" in out


def test_start_end_narrow_period(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys,
        "backtest",
        *BASE,
        "--split",
        "train",
        "--start",
        "2012-01-03",
        "--end",
        "2013-01-02",
        "--no-log",
        "--strategy",
        "buy_and_hold",
    )
    assert code == 0 and "2012-01-03 to 2013-01-02" in out
    assert not (workdir / "research" / "log.jsonl").exists()


def test_walkforward(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys,
        "walkforward",
        "--tickers",
        "SPY",
        "TLT",
        "--source",
        "csv",
        "--grid",
        "lookback=50,100",
        "--grid",
        "band=0,0.01",
        "--train-years",
        "3",
        "--test-years",
        "1",
    )
    assert code == 0, out
    assert "Settings chosen in each window" in out and "walk-forward @2x costs" in out
    code, out, _ = run(capsys, "log")
    assert "4 distinct variant(s)" in out and "walkforward" in out


def test_selfcheck(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "selfcheck", "--tickers", "SPY", "TLT", "--source", "csv")
    assert code == 0
    assert "(OK)" in out and "sma_trend: no look-ahead found" in out


def test_strategies_and_errors(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "strategies")
    assert "sma_trend" in out and "buy_and_hold" in out
    code, _, err = run(capsys, "backtest", "--tickers", "NOPE", "--source", "csv")
    assert code == 2 and "no file" in err
    code, _, err = run(capsys, "backtest", *BASE, "--param", "lookback")
    assert code == 2 and "name=value" in err
    code, _, err = run(capsys, "walkforward", *BASE, "--grid", "lookback")
    assert code == 2 and "name=v1" in err
    code, out, _ = run(capsys, "log")
    assert "0 run(s) logged" in out


def test_fetch_uses_cache_dir(
    workdir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(ticker: str, **_: object) -> object:
        return make_bars(5)

    monkeypatch.setattr(cli, "load_ticker", fake)
    code, out, _ = run(capsys, "fetch", "SPY", "--source", "stooq")
    assert code == 0 and "SPY: 5 days" in out


def test_module_entry_point() -> None:
    import subprocess
    import sys

    out = subprocess.run(
        [sys.executable, "-m", "trader", "--version"], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().startswith("trader ")


def test_export_writes_app_bundle(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Lock splits with an ordinary run first, as a person would.
    run(capsys, "backtest", *BASE, "--no-log")
    (workdir / "research" / "dashboard.json").write_text(
        json.dumps(
            {"runs": [{"title": "Trend", "tickers": ["SPY", "TLT"], "params": {"lookback": 50}}]}
        )
    )
    code, out, _ = run(capsys, "export", "--source", "csv", "--out", "results/latest.json")
    assert code == 0 and "gate check passed" in out
    bundle = json.loads((workdir / "results" / "latest.json").read_text())
    assert bundle["runs"][0]["title"] == "Trend" and bundle["source"] == "csv"
    assert not (workdir / "research" / "log.jsonl").exists()


def test_export_and_serve_need_split_dates_and_dashboard(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(capsys, "export", "--source", "csv", "--dashboard", "missing.json")
    assert code == 2 and "could not read" in err
    (workdir / "dash.json").write_text('{"runs": []}')
    code, _, err = run(capsys, "export", "--source", "csv", "--dashboard", "dash.json")
    assert code == 2 and "no split dates" in err
