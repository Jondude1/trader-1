import pytest

from trader.costs import ZERO_COST, CostModel


def test_rate_and_cost() -> None:
    c = CostModel(half_spread_bps=1, slippage_bps=2, commission_bps=0.5, fee_per_order=1.0)
    assert c.rate == pytest.approx(3.5e-4)
    assert c.cost(10_000, 2) == pytest.approx(3.5 + 2.0)
    assert ZERO_COST.cost(1e6, 10) == 0


def test_scaled_doubles_everything() -> None:
    c = CostModel(1, 2, 3, 4).scaled(2)
    assert c.to_dict() == {
        "half_spread_bps": 2,
        "slippage_bps": 4,
        "commission_bps": 6,
        "fee_per_order": 8,
    }


def test_negative_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        CostModel(slippage_bps=-1)
    with pytest.raises(ValueError, match="negative"):
        CostModel().scaled(-1)
