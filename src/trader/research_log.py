"""The research log: one line for every idea and every variant you test.

The research plan asks for a log of every idea tried, because each extra
variant raises the odds that the best one is luck. ``research/log.jsonl``
is append-only and meant to be committed. The command line writes to it on
every run (unless ``--no-log``), and the trial count it keeps feeds the
Deflated Sharpe Ratio.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOG_FILE = Path("research") / "log.jsonl"


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _jsonable(value: Any) -> Any:
    if isinstance(value, float) and value != value:  # NaN
        return None
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):  # numpy scalars
        return _jsonable(value.item())
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


@dataclass
class ResearchLog:
    path: Path = LOG_FILE

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for n, line in enumerate(self.path.read_text().splitlines(), start=1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{self.path}:{n} is not valid JSON") from exc
        return out

    def append(self, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "commit": _git_commit(),
        }
        entry.update(_jsonable(fields))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def trials(self, tickers: list[str] | None = None) -> list[dict[str, Any]]:
        """Distinct (strategy, settings) pairs tried outside the locked test period.

        A walk-forward run counts as every combination in its grid. Pass
        ``tickers`` to count only runs on that same set of tickers.
        """
        seen: dict[str, dict[str, Any]] = {}
        for e in self.entries():
            if e.get("split") == "test" or e.get("strategy") == "buy_and_hold":
                continue
            if tickers is not None and sorted(e.get("tickers") or []) != sorted(tickers):
                continue
            variants = e.get("variants") or [e.get("params") or {}]
            for params in variants:
                key = json.dumps([e.get("strategy"), params], sort_keys=True)
                sharpe = (e.get("metrics") or {}).get("sharpe") if len(variants) == 1 else None
                if key not in seen or sharpe is not None:
                    seen[key] = {"strategy": e.get("strategy"), "params": params, "sharpe": sharpe}
        return list(seen.values())

    def trial_count(self, tickers: list[str] | None = None) -> int:
        return len(self.trials(tickers))

    def trial_sharpes(self, tickers: list[str] | None = None) -> list[float]:
        return [float(t["sharpe"]) for t in self.trials(tickers) if t.get("sharpe") is not None]

    def test_uses(self) -> int:
        """How many times the locked test period has been looked at."""
        return sum(1 for e in self.entries() if e.get("split") == "test")
