"""Built-in strategies and a registry the command line uses to find them by name."""

from __future__ import annotations

from typing import Any

from trader.strategies.base import LookAheadError, Strategy, assert_causal
from trader.strategies.buy_and_hold import BuyAndHold
from trader.strategies.sma_trend import SmaTrend

REGISTRY: dict[str, type[Strategy]] = {
    BuyAndHold.name: BuyAndHold,
    SmaTrend.name: SmaTrend,
}


def make_strategy(name: str, **params: Any) -> Strategy:
    """Build a registered strategy by name with the given settings."""
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(f"unknown strategy {name!r}; choose one of {sorted(REGISTRY)}") from None
    return cls(**params)


__all__ = [
    "REGISTRY",
    "BuyAndHold",
    "LookAheadError",
    "SmaTrend",
    "Strategy",
    "assert_causal",
    "make_strategy",
]
