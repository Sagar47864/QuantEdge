"""Bounded inventory skew layered on top of reservation pricing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_PREC, Decimal, localcontext

from .models import StrategyInputError, as_decimal, require_positive


@dataclass(frozen=True, slots=True)
class InventoryPricingConfig:
    """Relative-price penalties with separate bid and ask sensitivities."""

    inventory_penalty_fraction: Decimal = Decimal("0.001")
    maximum_adjustment_fraction: Decimal = Decimal("0.02")
    bid_sensitivity: Decimal = Decimal("1")
    ask_sensitivity: Decimal = Decimal("1")
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        for name in (
            "inventory_penalty_fraction",
            "maximum_adjustment_fraction",
            "bid_sensitivity",
            "ask_sensitivity",
        ):
            value = require_positive(as_decimal(getattr(self, name), name), name, allow_zero=True)
            object.__setattr__(self, name, value)
        if self.maximum_adjustment_fraction >= 1:
            raise StrategyInputError("maximum_adjustment_fraction must be below one")
        if (
            isinstance(self.decimal_precision, bool)
            or not isinstance(self.decimal_precision, int)
            or self.decimal_precision < 1
        ):
            raise StrategyInputError("decimal_precision must be a positive integer")
        if self.decimal_precision > MAX_PREC:
            raise StrategyInputError("decimal_precision exceeds the Decimal implementation limit")


@dataclass(frozen=True, slots=True)
class InventoryPrice:
    reservation_price: Decimal
    bid_center: Decimal
    ask_center: Decimal
    normalized_inventory: Decimal
    bid_adjustment: Decimal
    ask_adjustment: Decimal


class InventoryPricer:
    def __init__(self, config: InventoryPricingConfig | None = None) -> None:
        self.config = config or InventoryPricingConfig()

    def adjust(
        self,
        reservation_price: Decimal,
        fair_value: Decimal,
        inventory: Decimal,
        maximum_inventory: Decimal,
        target_inventory: Decimal = Decimal(0),
    ) -> InventoryPrice:
        with localcontext() as context:
            context.prec = self.config.decimal_precision
            reservation = require_positive(
                as_decimal(reservation_price, "reservation_price"), "reservation_price"
            )
            fair = require_positive(as_decimal(fair_value, "fair_value"), "fair_value")
            current = as_decimal(inventory, "inventory")
            maximum = require_positive(
                as_decimal(maximum_inventory, "maximum_inventory"), "maximum_inventory"
            )
            target = as_decimal(target_inventory, "target_inventory")
            if target < -maximum or target > maximum:
                raise StrategyInputError("target inventory must be within configured position limits")

            delta = current - target
            if delta > 0:
                room = maximum - target
                normalized = min(Decimal(1), delta / room) if room > 0 else Decimal(1)
            elif delta < 0:
                room = maximum + target
                normalized = max(Decimal(-1), delta / room) if room > 0 else Decimal(-1)
            else:
                normalized = Decimal(0)

            penalty = normalized * self.config.inventory_penalty_fraction
            penalty = min(
                self.config.maximum_adjustment_fraction,
                max(-self.config.maximum_adjustment_fraction, penalty),
            )
            bid_penalty = min(
                self.config.maximum_adjustment_fraction,
                max(
                    -self.config.maximum_adjustment_fraction,
                    penalty * self.config.bid_sensitivity,
                ),
            )
            ask_penalty = min(
                self.config.maximum_adjustment_fraction,
                max(
                    -self.config.maximum_adjustment_fraction,
                    penalty * self.config.ask_sensitivity,
                ),
            )
            bid_adjustment = -fair * bid_penalty
            ask_adjustment = -fair * ask_penalty
            bid_center = reservation + bid_adjustment
            ask_center = reservation + ask_adjustment
            adjusted_reservation = (bid_center + ask_center) / Decimal(2)
            if min(bid_center, ask_center, adjusted_reservation) <= 0:
                raise StrategyInputError("inventory adjustment produced a nonpositive quote center")
            return InventoryPrice(
                reservation_price=adjusted_reservation,
                bid_center=bid_center,
                ask_center=ask_center,
                normalized_inventory=normalized,
                bid_adjustment=bid_adjustment,
                ask_adjustment=ask_adjustment,
            )
