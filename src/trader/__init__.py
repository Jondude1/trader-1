"""trader: an honest backtesting harness (stage 0 of the trading bot plan)."""

from trader.costs import CostModel
from trader.data import PriceData, load_prices
from trader.engine import BacktestResult, buy_and_hold_reference, run_backtest

__version__ = "0.1.0"

__all__ = [
    "BacktestResult",
    "CostModel",
    "PriceData",
    "__version__",
    "buy_and_hold_reference",
    "load_prices",
    "run_backtest",
]
