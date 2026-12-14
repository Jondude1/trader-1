"""Plain-text scorecards: a strategy next to buy-and-hold."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

ROWS: tuple[tuple[str, str, str], ...] = (
    ("period", "Period", "text"),
    ("years", "Years", "num1"),
    ("total_return", "Total return", "pct"),
    ("cagr", "Yearly growth (CAGR)", "pct"),
    ("volatility", "Volatility (yearly)", "pct"),
    ("sharpe", "Sharpe", "num2"),
    ("sortino", "Sortino", "num2"),
    ("max_drawdown", "Max drawdown", "pct"),
    ("max_drawdown_days", "Longest drawdown (days)", "int"),
    ("calmar", "Calmar", "num2"),
    ("exposure", "Time in market", "pct"),
    ("orders", "Orders", "int"),
    ("turnover_per_year", "Turnover per year", "num2"),
    ("costs_paid", "Costs paid ($)", "money"),
    ("psr", "Chance Sharpe > 0 (PSR)", "pct"),
    ("dsr", "Sharpe > 0 after all tries (DSR)", "pct"),
)

# Which direction is better, for the "beats buy-and-hold" lines.
HIGHER_IS_BETTER = {
    "cagr": True,
    "sharpe": True,
    "sortino": True,
    "max_drawdown": True,  # drawdowns are negative, so higher is shallower
    "calmar": True,
    "volatility": False,
}
LABELS = {key: label.lower() for key, label, _ in ROWS}


def _fmt(value: Any, kind: str) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return "-"
    if kind == "text":
        return str(value)
    v = float(value)
    return {
        "pct": f"{v * 100:.1f}%",
        "num1": f"{v:.1f}",
        "num2": f"{v:.2f}",
        "int": f"{round(v)}",
        "money": f"{v:,.0f}",
    }[kind]


def scorecard(columns: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    """A fixed-width table, one column per (title, metrics) pair."""
    table: list[list[str]] = [["", *[title for title, _ in columns]]]
    for key, label, kind in ROWS:
        if key == "period":
            vals = [f"{m.get('start', '?')} to {m.get('end', '?')}" for _, m in columns]
        else:
            if all(key not in m for _, m in columns):
                continue
            vals = [_fmt(m.get(key), kind) for _, m in columns]
        table.append([label, *vals])
    widths = [max(len(row[i]) for row in table) for i in range(len(table[0]))]
    lines = []
    for n, row in enumerate(table):
        cells = [row[0].ljust(widths[0])] + [
            c.rjust(w) for c, w in zip(row[1:], widths[1:], strict=True)
        ]
        lines.append("  ".join(cells).rstrip())
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines)


def verdict(
    strategy: Mapping[str, Any], strategy_2x: Mapping[str, Any], benchmark: Mapping[str, Any]
) -> list[str]:
    """Plain-language lines on how the strategy did against buy-and-hold."""
    lines = []
    wins = [
        k
        for k, hib in HIGHER_IS_BETTER.items()
        if (strategy_2x.get(k) is not None and benchmark.get(k) is not None)
        and ((strategy_2x[k] > benchmark[k]) if hib else (strategy_2x[k] < benchmark[k]))
    ]
    if wins:
        named = ", ".join(LABELS[k] for k in wins)
        lines.append(f"At double costs it beats buy-and-hold on: {named}.")
    else:
        lines.append("At double costs it does not beat buy-and-hold on any headline measure.")
    if strategy.get("cagr") is not None and strategy_2x.get("cagr") is not None:
        drag = (strategy["cagr"] - strategy_2x["cagr"]) * 100
        lines.append(f"Doubling costs takes {drag:.2f} points a year off its growth.")
    dsr = strategy.get("dsr")
    if dsr is not None and dsr == dsr:
        lines.append(
            f"After counting {strategy.get('trials', '?')} variant(s) tried, the chance its true "
            f"Sharpe is above zero is about {dsr * 100:.0f}%. That is not a test of beating "
            "buy-and-hold; compare the columns for that."
        )
    return lines
