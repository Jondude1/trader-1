"""Trading cost model.

Every trade pays, as a fraction of the dollars traded:

* half the bid-ask spread (you buy at the ask and sell at the bid),
* slippage (the price moving against you while the order fills),
* any percentage commission or exchange fee,

plus an optional flat fee per order. "Commission-free" brokers still charge
the first two. The research plan's rule is to re-run every result at double
cost with :meth:`CostModel.scaled`; a strategy that only works at zero cost
does not work.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

BPS = 1e-4


@dataclass(frozen=True)
class CostModel:
    half_spread_bps: float = 1.0
    slippage_bps: float = 2.0
    commission_bps: float = 0.0
    fee_per_order: float = 0.0

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if value < 0:
                raise ValueError(f"{name} cannot be negative")

    @property
    def rate(self) -> float:
        """Proportional cost per dollar traded."""
        return (self.half_spread_bps + self.slippage_bps + self.commission_bps) * BPS

    def scaled(self, factor: float) -> CostModel:
        """The same model with every component multiplied by ``factor``."""
        if factor < 0:
            raise ValueError("factor cannot be negative")
        return CostModel(
            half_spread_bps=self.half_spread_bps * factor,
            slippage_bps=self.slippage_bps * factor,
            commission_bps=self.commission_bps * factor,
            fee_per_order=self.fee_per_order * factor,
        )

    def cost(self, notional: float, n_orders: int) -> float:
        """Total cost of trading ``notional`` dollars across ``n_orders`` orders."""
        return self.rate * notional + self.fee_per_order * n_orders

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


ZERO_COST = CostModel(0.0, 0.0, 0.0, 0.0)
