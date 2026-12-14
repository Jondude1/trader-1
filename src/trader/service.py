"""Structured runs for the phone app: request in, JSON-ready result out.

The command line prints scorecards for a person at a terminal. The Android app
needs the same numbers as data, so this module runs a backtest or walk-forward
from a plain dictionary and returns a JSON-ready dictionary. ``trader export``
uses it to publish the daily results the app shows, and ``trader serve`` uses
it to run new backtests the app asks for.

Two guard rails are stricter here than on the command line:

* The locked test period can never be reached. Only ``research``, ``train``
  and ``validation`` are accepted, and ``end`` is clipped to the split. The
  one final check stays a deliberate ``--final`` run at a terminal.
* Every request is validated before any data is touched, with limits on the
  number of tickers, the grid size and every number, so a bad request gets a
  clear message instead of a stack trace.
"""

from __future__ import annotations

import inspect
import math
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd

from trader import __version__
from trader.costs import CostModel
from trader.data import PriceData
from trader.engine import BacktestResult, buy_and_hold_reference, run_backtest
from trader.metrics import deflated_sharpe_ratio, summarize
from trader.report import verdict
from trader.research_log import ResearchLog, _git_commit, _jsonable
from trader.strategies import REGISTRY, BuyAndHold, LookAheadError, assert_causal
from trader.validation import Splits, expand_grid, walk_forward

#: Bump when the JSON shape changes in a way the app has to know about.
SCHEMA_VERSION = 1

APP_SPLITS = ("research", "train", "validation")
KINDS = ("backtest", "walkforward")
MAX_TICKERS = 10
MAX_VARIANTS = 50
MAX_CURVE_POINTS = 1200
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=]{0,14}$")

#: Loads aligned prices for a list of tickers.
PriceLoader = Callable[[list[str]], PriceData]


class RequestError(ValueError):
    """The request itself is wrong; the message says how, in plain words."""


def _number(data: Mapping[str, Any], key: str, default: float, low: float, high: float) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise RequestError(f"{key} must be a number")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise RequestError(f"{key} must be between {low:g} and {high:g}")
    return value


def _setting(name: str, value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        raise RequestError(f"setting {name!r} must be a number or text")
    if isinstance(value, int | float):
        if not math.isfinite(float(value)):
            raise RequestError(f"setting {name!r} must be a finite number")
        return value
    if isinstance(value, str) and len(value) <= 40:
        return value
    raise RequestError(f"setting {name!r} must be a number or short text")


def strategy_catalog() -> list[dict[str, Any]]:
    """The strategies a person can run, with each setting's default.

    Buy-and-hold is left out: it is the benchmark every run is scored against.
    """
    out = []
    for name, cls in sorted(REGISTRY.items()):
        if cls is BuyAndHold:
            continue
        doc = (cls.__doc__ or "").strip().splitlines()
        params = [
            {"name": p.name, "default": p.default}
            for p in inspect.signature(cls.__init__).parameters.values()
            if p.name != "self" and p.default is not inspect.Parameter.empty
        ]
        out.append({"name": name, "summary": doc[0] if doc else "", "params": params})
    return out


@dataclass(frozen=True)
class RunRequest:
    """A validated request for one backtest or walk-forward."""

    kind: str
    tickers: tuple[str, ...]
    strategy: str
    params: dict[str, Any] = field(default_factory=dict)
    grid: dict[str, list[Any]] = field(default_factory=dict)
    split: str = "research"
    start: str | None = None
    end: str | None = None
    capital: float = 100_000.0
    cash_rate: float = 0.0
    costs: CostModel = field(default_factory=CostModel)
    train_years: float = 5.0
    test_years: float = 1.0
    metric: str = "sharpe"
    note: str = ""
    title: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunRequest:
        if not isinstance(data, Mapping):
            raise RequestError("the request must be a JSON object")
        kind = data.get("kind", "backtest")
        if kind not in KINDS:
            raise RequestError(f"kind must be one of {list(KINDS)}")

        raw_tickers = data.get("tickers")
        if not isinstance(raw_tickers, list) or not raw_tickers:
            raise RequestError("tickers must be a list with at least one ticker")
        tickers: list[str] = []
        for t in raw_tickers:
            if not isinstance(t, str) or not TICKER_RE.match(t.strip().upper()):
                raise RequestError(f"{t!r} is not a ticker symbol")
            sym = t.strip().upper()
            if sym not in tickers:
                tickers.append(sym)
        if len(tickers) > MAX_TICKERS:
            raise RequestError(f"at most {MAX_TICKERS} tickers per run")

        strategy = data.get("strategy", "sma_trend")
        runnable = {s["name"] for s in strategy_catalog()}
        if strategy not in runnable:
            raise RequestError(f"strategy must be one of {sorted(runnable)}")

        split = data.get("split", "research")
        if split not in APP_SPLITS:
            raise RequestError(
                "split must be research, train or validation; the test period is locked "
                "and only opens with a deliberate --final run at a terminal"
            )

        params: dict[str, Any] = {}
        grid: dict[str, list[Any]] = {}
        if kind == "backtest":
            raw = data.get("params") or {}
            if not isinstance(raw, Mapping):
                raise RequestError("params must be an object of name: value")
            params = {str(k): _setting(str(k), v) for k, v in raw.items()}
        else:
            raw_grid = data.get("grid") or {}
            if not isinstance(raw_grid, Mapping) or not raw_grid:
                raise RequestError("a walk-forward needs a grid of settings to choose from")
            for k, values in raw_grid.items():
                if not isinstance(values, list) or not values:
                    raise RequestError(f"grid {k!r} must be a list of values")
                grid[str(k)] = [_setting(str(k), v) for v in values]
            if len(expand_grid(grid)) > MAX_VARIANTS:
                raise RequestError(f"the grid may hold at most {MAX_VARIANTS} combinations")

        dates: dict[str, str | None] = {}
        for key in ("start", "end"):
            value = data.get(key)
            if value in (None, ""):
                dates[key] = None
                continue
            try:
                dates[key] = str(pd.Timestamp(str(value)).date())
            except (ValueError, TypeError):
                raise RequestError(f"{key} must be a date like 2010-01-31") from None

        costs = CostModel(
            _number(data, "half_spread_bps", 1.0, 0, 500),
            _number(data, "slippage_bps", 2.0, 0, 500),
            _number(data, "commission_bps", 0.0, 0, 500),
            _number(data, "fee_per_order", 0.0, 0, 1000),
        )
        metric = data.get("metric", "sharpe")
        if metric not in ("sharpe", "sortino", "calmar", "cagr"):
            raise RequestError("metric must be sharpe, sortino, calmar or cagr")
        note = data.get("note", "")
        title = data.get("title", "")
        if not isinstance(note, str) or len(note) > 500:
            raise RequestError("note must be text of at most 500 characters")
        if not isinstance(title, str) or len(title) > 80:
            raise RequestError("title must be text of at most 80 characters")
        return cls(
            kind=kind,
            tickers=tuple(tickers),
            strategy=strategy,
            params=params,
            grid=grid,
            split=split,
            start=dates["start"],
            end=dates["end"],
            capital=_number(data, "capital", 100_000.0, 100, 1e9),
            cash_rate=_number(data, "cash_rate", 0.0, 0, 0.2),
            costs=costs,
            train_years=_number(data, "train_years", 5.0, 1, 20),
            test_years=_number(data, "test_years", 1.0, 0.25, 5),
            metric=metric,
            note=note.strip(),
            title=title.strip(),
        )


def _period(req: RunRequest, splits: Splits) -> tuple[pd.Timestamp | None, pd.Timestamp]:
    start, end = splits.bounds(req.split)
    assert end is not None  # every app split ends before the test period
    if req.start:
        start = (
            max(pd.Timestamp(req.start), start) if start is not None else pd.Timestamp(req.start)
        )
    if req.end:
        end = min(pd.Timestamp(req.end), end)
    if start is not None and start >= end:
        raise RequestError("the start date must come before the end date")
    return start, end


def downsample(curves: pd.DataFrame, limit: int = MAX_CURVE_POINTS) -> pd.DataFrame:
    """Keep at most ``limit`` rows for a phone chart, always keeping the last day
    and each column's deepest drawdown day so the picture stays honest."""
    n = len(curves)
    if n <= limit:
        return curves
    keep = set(range(0, n, math.ceil(n / (limit - 1 - len(curves.columns)))))
    keep.add(n - 1)
    for col in curves.columns:
        series = curves[col]
        trough = int(np.argmin((series / series.cummax() - 1.0).to_numpy()))
        keep.add(trough)
    return curves.iloc[sorted(keep)]


def _curve(columns: Mapping[str, pd.Series]) -> dict[str, Any]:
    frame = downsample(pd.DataFrame(dict(columns)))
    out: dict[str, Any] = {"dates": [str(pd.Timestamp(d).date()) for d in frame.index]}
    for col in frame.columns:
        out[str(col)] = [round(float(v), 2) for v in frame[col]]
    return out


def _summary(res: BacktestResult) -> dict[str, Any]:
    return summarize(
        res.equity, res.initial_capital, res.trades, res.weights, float(res.daily_costs.sum())
    )


def _describe(req: RunRequest) -> str:
    if req.title:
        return req.title
    what = "walk-forward " + req.strategy if req.kind == "walkforward" else req.strategy
    if req.kind == "backtest" and req.params:
        what += " " + ", ".join(f"{k}={v}" for k, v in req.params.items())
    return f"{what} on {', '.join(req.tickers)}"


def run_request(
    req: RunRequest,
    load: PriceLoader,
    splits: Splits,
    log: ResearchLog,
    source: str,
    record: bool = True,
) -> dict[str, Any]:
    """Run ``req`` and return the app's JSON shape for one run.

    With ``record`` the run is appended to the research log first, exactly as
    the command line does, so phone runs count toward the Deflated Sharpe.
    """
    prices = load(list(req.tickers))
    start, end = _period(req, splits)
    factory = REGISTRY[req.strategy]
    try:
        factory(**(req.params if req.kind == "backtest" else expand_grid(req.grid)[0]))
    except (TypeError, ValueError) as exc:
        raise RequestError(f"bad setting for {req.strategy}: {exc}") from None

    windows: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] | None = None
    if req.kind == "backtest":
        strategy = factory(**req.params)
        params: dict[str, Any] = strategy.params
        kw: dict[str, Any] = {
            "start": start,
            "end": end,
            "initial_capital": req.capital,
            "cash_rate": req.cash_rate,
        }
        res = run_backtest(prices, strategy, costs=req.costs, **kw)
        res2 = run_backtest(prices, strategy, costs=req.costs.scaled(2.0), **kw)
    else:
        params = {"grid": req.grid}
        variants = expand_grid(req.grid)
        wf_kw: dict[str, Any] = {
            "grid": req.grid,
            "train_days": int(req.train_years * 252),
            "test_days": int(req.test_years * 252),
            "metric": req.metric,
            "start": start,
            "end": end,
            "initial_capital": req.capital,
        }
        try:
            wf = walk_forward(prices, factory, costs=req.costs, **wf_kw)
            wf2 = walk_forward(prices, factory, costs=req.costs.scaled(2.0), **wf_kw)
        except ValueError as exc:
            raise RequestError(str(exc)) from None
        res, res2 = wf.result, wf2.result
        score_key = f"train_{req.metric}"
        for row in wf.windows.to_dict(orient="records"):
            windows.append(
                {
                    "train_start": str(row["train_start"]),
                    "train_end": str(row["train_end"]),
                    "test_start": str(row["test_start"]),
                    "test_end": str(row["test_end"]),
                    "chosen": row["chosen"],
                    "train_score": row[score_key],
                }
            )

    bench = run_backtest(
        prices,
        BuyAndHold(),
        costs=req.costs,
        start=res.start,
        end=res.end,
        initial_capital=req.capital,
        cash_rate=req.cash_rate,
    )
    s1, s2, b1 = _summary(res), _summary(res2), _summary(bench)
    log_id = None
    if record:
        entry = log.append(
            kind=req.kind,
            split=req.split,
            strategy=req.strategy,
            params=params,
            variants=variants,
            tickers=prices.tickers,
            source=source,
            start=s1["start"],
            end=s1["end"],
            costs=req.costs.to_dict(),
            note=req.note,
            metrics=s1,
            metrics_2x=s2,
            benchmark=b1,
            via="app",
            **({"windows": windows} if windows else {}),
        )
        log_id = entry["id"]
    trials = max(log.trial_count(prices.tickers), len(variants or [params]))
    s1["trials"] = trials
    s1["dsr"] = deflated_sharpe_ratio(res.returns, trials, log.trial_sharpes(prices.tickers))
    run = {
        "id": log_id or f"{req.kind}-{'-'.join(prices.tickers)}-{req.strategy}",
        "kind": req.kind,
        "title": _describe(req),
        "tickers": prices.tickers,
        "strategy": req.strategy,
        "params": params,
        "split": req.split,
        "source": source,
        "costs": req.costs.to_dict(),
        "capital": req.capital,
        "note": req.note,
        "ran_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "logged": record,
        "columns": {"strategy": s1, "strategy_2x": s2, "buy_and_hold": b1},
        "verdict": verdict(s1, s2, b1),
        "curve": _curve(
            {"strategy": res.equity, "strategy_2x": res2.equity, "buy_and_hold": bench.equity}
        ),
        "windows": windows,
    }
    return dict(_jsonable(run))


def selfcheck(prices: PriceData) -> dict[str, Any]:
    """The stage 0 gate as data: engine buy-and-hold vs closed form, and no look-ahead."""
    costs = CostModel()
    res = run_backtest(prices, BuyAndHold(), costs=costs)
    ref = buy_and_hold_reference(prices, costs=costs)
    rel = float(((res.equity - ref).abs() / ref).max())
    engine_ok = rel < 1e-9 and len(res.trades) == len(prices.tickers)
    checks = []
    for name, cls in sorted(REGISTRY.items()):
        try:
            assert_causal(cls(), prices)
            checks.append({"name": name, "causal": True, "message": "no look-ahead found"})
        except LookAheadError as exc:
            checks.append({"name": name, "causal": False, "message": str(exc)})
    return {
        "ok": engine_ok and all(c["causal"] for c in checks),
        "tickers": prices.tickers,
        "days": len(res.equity),
        "max_difference": rel,
        "strategies": checks,
    }


def log_summary(log: ResearchLog, recent: int = 50) -> dict[str, Any]:
    """Counts and the newest entries of the research log, for the app's Log screen."""
    entries = log.entries()
    rows = []
    for e in reversed(entries[-recent:]):
        metrics = e.get("metrics") or {}
        bench = e.get("benchmark") or {}
        rows.append(
            {
                "id": e.get("id"),
                "time": e.get("time"),
                "kind": e.get("kind"),
                "split": e.get("split"),
                "strategy": e.get("strategy"),
                "params": e.get("params"),
                "tickers": e.get("tickers") or [],
                "start": e.get("start"),
                "end": e.get("end"),
                "sharpe": metrics.get("sharpe"),
                "cagr": metrics.get("cagr"),
                "max_drawdown": metrics.get("max_drawdown"),
                "benchmark_sharpe": bench.get("sharpe"),
                "note": e.get("note") or "",
                "via": e.get("via") or "terminal",
            }
        )
    return dict(
        _jsonable(
            {
                "runs": len(entries),
                "variants": log.trial_count(),
                "test_uses": log.test_uses(),
                "recent": rows,
            }
        )
    )


def build_bundle(
    specs: list[Mapping[str, Any]],
    load: PriceLoader,
    splits: Splits,
    log: ResearchLog,
    source: str,
) -> dict[str, Any]:
    """The daily results file the app reads: gate check, example runs, log summary.

    Runs here are never recorded in the research log; they repeat the same
    published examples every day and are not new ideas.
    """
    requests = [RunRequest.from_dict(s) for s in specs]
    all_tickers = list(dict.fromkeys(t for r in requests for t in r.tickers))
    prices = load(all_tickers) if all_tickers else None
    runs = [run_request(r, load, splits, log, source, record=False) for r in requests]
    data_range = (
        {
            "first": str(prices.dates[0].date()),
            "last": str(prices.dates[-1].date()),
            "tickers": prices.tickers,
        }
        if prices is not None
        else None
    )
    bundle = {
        "schema": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "trader_version": __version__,
        "commit": _git_commit(),
        "source": source,
        "data": data_range,
        "splits": {"validation_start": splits.validation_start, "test_start": splits.test_start},
        "selfcheck": selfcheck(prices) if prices is not None else None,
        "runs": runs,
        "log": log_summary(log),
    }
    return dict(_jsonable(bundle))


class RunLock:
    """One run at a time: runs are CPU-heavy and append to the same log file."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def __enter__(self) -> None:
        if not self._lock.acquire(timeout=600):
            raise RequestError("another run is still going; try again in a minute")

    def __exit__(self, *_: object) -> None:
        self._lock.release()
