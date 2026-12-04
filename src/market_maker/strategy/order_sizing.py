"""Position-capacity-aware passive order sizing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_PREC, Decimal, localcontext

from .models import ExposureState, StrategyInputError, as_decimal, floor_to_step, require_positive


@dataclass(frozen=True, slots=True)
class OrderSizingConfig:
    """Development quantities; final exchange lot rules come from the caller."""

    base_order_size: Decimal = Decimal("1")
    maximum_order_size: Decimal = Decimal("5")
    positive_inventory_bid_sensitivity: Decimal = Decimal("1")
    negative_inventory_ask_sensitivity: Decimal = Decimal("1")
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        for name in ("base_order_size", "maximum_order_size"):
            value = require_positive(as_decimal(getattr(self, name), name), name)
            object.__setattr__(self, name, value)
        for name in (
            "positive_inventory_bid_sensitivity",
            "negative_inventory_ask_sensitivity",
        ):
            value = require_positive(as_decimal(getattr(self, name), name), name, allow_zero=True)
            object.__setattr__(self, name, value)
        if self.maximum_order_size < self.base_order_size:
            raise StrategyInputError("maximum_order_size cannot be below base_order_size")
        if isinstance(self.decimal_precision, bool) or not isinstance(self.decimal_precision, int) or self.decimal_precision < 1:
            raise StrategyInputError("decimal_precision must be a positive integer")
        if self.decimal_precision > MAX_PREC:
            raise StrategyInputError("decimal_precision exceeds the Decimal implementation limit")


@dataclass(frozen=True, slots=True)
class OrderSizes:
    bid_quantity: Decimal
    ask_quantity: Decimal
    remaining_buy_capacity: Decimal
    remaining_sell_capacity: Decimal


class OrderSizer:
    def __init__(self, config: OrderSizingConfig | None = None) -> None:
        self.config = config or OrderSizingConfig()

    def calculate(
        self,
        exposure: ExposureState,
        maximum_inventory: Decimal,
        target_inventory: Decimal,
        lot_size: Decimal,
    ) -> OrderSizes:
        if not isinstance(exposure, ExposureState) or not exposure.is_complete:
            raise StrategyInputError("complete exposure, including both working sides, is required")
        with localcontext() as context:
            context.prec = self.config.decimal_precision
            maximum = require_positive(
                as_decimal(maximum_inventory, "maximum_inventory"), "maximum_inventory"
            )
            target = as_decimal(target_inventory, "target_inventory")
            lot = require_positive(as_decimal(lot_size, "lot_size"), "lot_size")
            if target < -maximum or target > maximum:
                raise StrategyInputError("target inventory must be within position limits")

            inventory = exposure.inventory
            buy_capacity = max(
                Decimal(0), maximum - inventory - exposure.working_bid_quantity
            )
            sell_capacity = max(
                Decimal(0), inventory + maximum - exposure.working_ask_quantity
            )
            long_fraction = self._normalized_long_inventory(inventory, target, maximum)
            short_fraction = self._normalized_short_inventory(inventory, target, maximum)
            bid_scale = max(
                Decimal(0),
                Decimal(1)
                - self.config.positive_inventory_bid_sensitivity * long_fraction,
            )
            ask_scale = max(
                Decimal(0),
                Decimal(1)
                - self.config.negative_inventory_ask_sensitivity * short_fraction,
            )
            bid_quantity = floor_to_step(
                min(self.config.maximum_order_size, self.config.base_order_size * bid_scale, buy_capacity),
                lot,
                self.config.decimal_precision,
            )
            ask_quantity = floor_to_step(
                min(self.config.maximum_order_size, self.config.base_order_size * ask_scale, sell_capacity),
                lot,
                self.config.decimal_precision,
            )
            return OrderSizes(
                bid_quantity=bid_quantity,
                ask_quantity=ask_quantity,
                remaining_buy_capacity=buy_capacity,
                remaining_sell_capacity=sell_capacity,
            )

    @staticmethod
    def _normalized_long_inventory(
        inventory: Decimal, target: Decimal, maximum: Decimal
    ) -> Decimal:
        if inventory <= target:
            return Decimal(0)
        room = maximum - target
        return min(Decimal(1), (inventory - target) / room) if room > 0 else Decimal(1)

    @staticmethod
    def _normalized_short_inventory(
        inventory: Decimal, target: Decimal, maximum: Decimal
    ) -> Decimal:
        if inventory >= target:
            return Decimal(0)
        room = maximum + target
        return min(Decimal(1), (target - inventory) / room) if room > 0 else Decimal(1)

