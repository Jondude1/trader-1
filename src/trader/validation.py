"""Honest out-of-sample testing: a locked final test period and walk-forward runs.

The research plan's rules, as code:

* History is split into **train** (fit ideas), **validation** (tune
  settings) and a **test** period you look at once, at the end. The split
  dates are written to ``research/splits.json`` and committed, so the test
  period can't quietly move.
* **Walk-forward**: pick settings on a rolling training window, trade them on
  the next window the picker never saw, roll forward, and stitch the unseen
  windows into one result.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from trader.costs import CostModel
from trader.data import DateLike, PriceData
from trader.engine import BacktestResult, run_backtest
from trader.metrics import summarize
from trader.strategies.base import Strategy

SPLITS_FILE = Path("research") / "splits.json"
#: The example runs published every day for the phone app.
DASHBOARD_FILE = Path("research") / "dashboard.json"
SPLIT_NAMES = ("train", "validation", "research", "test", "all")


@dataclass(frozen=True)
class Splits:
    """Dates where validation and the locked test period begin."""

    validation_start: str
    test_start: str

    def __post_init__(self) -> None:
        if pd.Timestamp(self.validation_start) >= pd.Timestamp(self.test_start):
            raise ValueError("validation_start must come before test_start")

    def bounds(self, name: str) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
        """(start, end) for a split; ``research`` is train plus validation."""
        v = pd.Timestamp(self.validation_start)
        t = pd.Timestamp(self.test_start)
        day = pd.Timedelta(days=1)
        table: dict[str, tuple[pd.Timestamp | None, pd.Timestamp | None]] = {
            "train": (None, v - day),
            "validation": (v, t - day),
            "research": (None, t - day),
            "test": (t, None),
            "all": (None, None),
        }
        if name not in table:
            raise ValueError(f"unknown split {name!r}; choose one of {SPLIT_NAMES}")
        return table[name]

    @classmethod
    def from_fractions(
        cls, dates: pd.DatetimeIndex, validation: float = 0.2, test: float = 0.2
    ) -> Splits:
        if not (0 < validation < 1 and 0 < test < 1 and validation + test < 1):
            raise ValueError("fractions must be between 0 and 1 and leave room for training")
        n = len(dates)
        t_idx = int(n * (1 - test))
        v_idx = int(n * (1 - test - validation))
        return cls(str(dates[v_idx].date()), str(dates[t_idx].date()))


def load_splits(path: Path = SPLITS_FILE) -> Splits | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    return Splits(validation_start=data["validation_start"], test_start=data["test_start"])


def save_splits(splits: Splits, path: Path = SPLITS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(splits), indent=2) + "\n")


def expand_grid(grid: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]]:
    """Every combination of the settings in ``grid``."""
    if not grid:
        return [{}]
    keys = list(grid)
    return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*grid.values())]


class StitchedStrategy(Strategy):
    """Uses a different, already-chosen strategy for each range of decision dates.

    Each segment is ``(first_decision_date, last_decision_date, strategy)``.
    A decision made at a day's close trades at the next open, so a walk-forward
    window's first decision is made on the last bar of its training window.
    Later segments overwrite earlier ones where their dates touch.
    """

    name = "walk_forward"

    def __init__(self, segments: list[tuple[pd.Timestamp, pd.Timestamp, Strategy]]) -> None:
        super().__init__(
            segments=[(str(s.date()), str(e.date()), st.describe()) for s, e, st in segments]
        )
        self.segments = segments

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        out = pd.DataFrame(float("nan"), index=prices.dates, columns=prices.tickers)
        for first, last, strat in self.segments:
            # Each segment only ever sees history up to its own last decision.
            w = strat.target_weights(prices.slice(None, last))
            rows = w.loc[first:last]
            out.loc[rows.index, rows.columns] = rows
        return out


@dataclass
class WalkForwardResult:
    result: BacktestResult
    windows: pd.DataFrame  # one row per window: dates, chosen settings, scores
    n_variants: int


def walk_forward(
    prices: PriceData,
    factory: Callable[..., Strategy],
    grid: Mapping[str, Sequence[Any]],
    train_days: int = 5 * 252,
    test_days: int = 252,
    metric: str = "sharpe",
    costs: CostModel | None = None,
    start: DateLike = None,
    end: DateLike = None,
    initial_capital: float = 100_000.0,
) -> WalkForwardResult:
    """Pick settings on each training window, trade them on the next unseen window.

    Windows step forward by ``test_days``. Settings are chosen by ``metric``
    (any key of :func:`trader.metrics.summarize`; higher is better) using only
    that window's training days.
    """
    if train_days < 20 or test_days < 1:
        raise ValueError("train_days must be at least 20 and test_days at least 1")
    costs = costs if costs is not None else CostModel()
    span = prices.slice(start, end)
    dates = span.dates
    combos = expand_grid(grid)
    if len(dates) < train_days + test_days:
        raise ValueError(
            f"need at least {train_days + test_days} bars for one window; have {len(dates)}"
        )
    history = prices.slice(None, end)

    segments: list[tuple[pd.Timestamp, pd.Timestamp, Strategy]] = []
    rows: list[dict[str, Any]] = []
    i = train_days
    while i < len(dates):
        tr_start, tr_end = dates[i - train_days], dates[i - 1]
        te_start, te_end = dates[i], dates[min(i + test_days, len(dates)) - 1]
        train_hist = history.slice(None, tr_end)
        best: tuple[float, dict[str, Any]] | None = None
        for params in combos:
            res = run_backtest(
                train_hist,
                factory(**params),
                costs=costs,
                start=tr_start,
                initial_capital=initial_capital,
            )
            score = summarize(res.equity, initial_capital, res.trades, res.weights)[metric]
            score = float("-inf") if pd.isna(score) else float(score)
            if best is None or score > best[0]:
                best = (score, params)
        assert best is not None
        # Decide from the training window's last close; trade from te_start.
        segments.append((tr_end, te_end, factory(**best[1])))
        rows.append(
            {
                "train_start": tr_start.date(),
                "train_end": tr_end.date(),
                "test_start": te_start.date(),
                "test_end": te_end.date(),
                "chosen": best[1],
                f"train_{metric}": best[0],
            }
        )
        i += test_days

    stitched = StitchedStrategy(segments)
    first_test = dates[train_days]
    result = run_backtest(
        history,
        stitched,
        costs=costs,
        start=first_test,
        end=segments[-1][1],
        initial_capital=initial_capital,
    )
    return WalkForwardResult(result=result, windows=pd.DataFrame(rows), n_variants=len(combos))
