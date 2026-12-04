"""Stateless adaptive half-spread calculation with explicit smoothing input."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_PREC, Decimal, localcontext

from .models import StrategyInputError, as_decimal, finite_float, require_positive


@dataclass(frozen=True, slots=True)
class SpreadOptimizerConfig:
    """Spread fractions are relative to fair value; defaults are development-only."""

    base_half_spread_fraction: Decimal = Decimal("0.0001")
    minimum_half_spread_fraction: Decimal = Decimal("0.00005")
    maximum_half_spread_fraction: Decimal = Decimal("0.05")
    volatility_multiplier: Decimal = Decimal("1")
    inventory_spread_fraction: Decimal = Decimal("0.0002")
    transaction_cost_multiplier: Decimal = Decimal("1")
    toxicity_multiplier: Decimal = Decimal("1")
    volatility_shock_multiplier: Decimal = Decimal("2")
    smoothing_alpha: Decimal = Decimal("0.5")
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        nonnegative = (
            "base_half_spread_fraction",
            "minimum_half_spread_fraction",
            "volatility_multiplier",
            "inventory_spread_fraction",
            "transaction_cost_multiplier",
            "toxicity_multiplier",
        )
        for name in nonnegative:
            value = require_positive(as_decimal(getattr(self, name), name), name, allow_zero=True)
            object.__setattr__(self, name, value)
        maximum = require_positive(
            as_decimal(self.maximum_half_spread_fraction, "maximum_half_spread_fraction"),
            "maximum_half_spread_fraction",
        )
        object.__setattr__(self, "maximum_half_spread_fraction", maximum)
        shock_multiplier = require_positive(
            as_decimal(self.volatility_shock_multiplier, "volatility_shock_multiplier"),
            "volatility_shock_multiplier",
        )
        if shock_multiplier < 1:
            raise StrategyInputError("volatility_shock_multiplier must be at least one")
        object.__setattr__(self, "volatility_shock_multiplier", shock_multiplier)
        smoothing = as_decimal(self.smoothing_alpha, "smoothing_alpha")
        if smoothing < 0 or smoothing > 1:
            raise StrategyInputError("smoothing_alpha must be between zero and one")
        object.__setattr__(self, "smoothing_alpha", smoothing)
        if self.minimum_half_spread_fraction <= 0:
            raise StrategyInputError("minimum_half_spread_fraction must be positive")
        if self.minimum_half_spread_fraction > maximum:
            raise StrategyInputError("minimum half-spread cannot exceed maximum half-spread")
        if isinstance(self.decimal_precision, bool) or not isinstance(self.decimal_precision, int) or self.decimal_precision < 1:
            raise StrategyInputError("decimal_precision must be a positive integer")
        if self.decimal_precision > MAX_PREC:
            raise StrategyInputError("decimal_precision exceeds the Decimal implementation limit")


@dataclass(frozen=True, slots=True)
class SpreadEstimate:
    applied_half_spread: Decimal
    unclamped_half_spread: Decimal
    base_component: Decimal
    volatility_component: Decimal
    inventory_component: Decimal
    transaction_cost_component: Decimal
    toxicity_component: Decimal
    volatility_shock: bool
    fees_included: bool


class AdaptiveSpreadOptimizer:
    def __init__(self, config: SpreadOptimizerConfig | None = None) -> None:
        self.config = config or SpreadOptimizerConfig()

    def calculate(
        self,
        fair_value: Decimal,
        theoretical_half_spread: Decimal,
        relative_volatility: float,
        normalized_inventory: Decimal | float,
        *,
        volatility_shock: bool = False,
        fee_fraction_per_side: Decimal | None = None,
        toxicity_fraction_per_side: Decimal | None = None,
        previous_half_spread: Decimal | None = None,
    ) -> SpreadEstimate:
        with localcontext() as context:
            context.prec = self.config.decimal_precision
            fair = require_positive(as_decimal(fair_value, "fair_value"), "fair_value")
            theoretical = require_positive(
                as_decimal(theoretical_half_spread, "theoretical_half_spread"),
                "theoretical_half_spread",
                allow_zero=True,
            )
            volatility = finite_float(
                relative_volatility, "relative_volatility", allow_negative=False
            )
            inventory = as_decimal(normalized_inventory, "normalized_inventory")
            if inventory < -1 or inventory > 1:
                raise StrategyInputError("normalized_inventory must be between -1 and 1")
            if not isinstance(volatility_shock, bool):
                raise StrategyInputError("volatility_shock must be a bool")
            fees = (
                None
                if fee_fraction_per_side is None
                else require_positive(
                    as_decimal(fee_fraction_per_side, "fee_fraction_per_side"),
                    "fee_fraction_per_side",
                    allow_zero=True,
                )
            )
            toxicity = (
                None
                if toxicity_fraction_per_side is None
                else require_positive(
                    as_decimal(toxicity_fraction_per_side, "toxicity_fraction_per_side"),
                    "toxicity_fraction_per_side",
                    allow_zero=True,
                )
            )

            base = fair * self.config.base_half_spread_fraction
            base = max(base, theoretical)
            volatility_component = (
                fair * Decimal(str(volatility)) * self.config.volatility_multiplier
            )
            inventory_component = (
                fair * abs(inventory) * self.config.inventory_spread_fraction
            )
            fee_component = (
                Decimal(0)
                if fees is None
                else fair * fees * self.config.transaction_cost_multiplier
            )
            toxicity_component = (
                Decimal(0)
                if toxicity is None
                else fair * toxicity * self.config.toxicity_multiplier
            )
            raw = (
                base
                + volatility_component
                + inventory_component
                + fee_component
                + toxicity_component
            )
            if volatility_shock:
                raw *= self.config.volatility_shock_multiplier

            minimum = fair * self.config.minimum_half_spread_fraction
            maximum = fair * self.config.maximum_half_spread_fraction
            bounded = min(maximum, max(minimum, raw))
            if previous_half_spread is not None:
                previous = require_positive(
                    as_decimal(previous_half_spread, "previous_half_spread"),
                    "previous_half_spread",
                )
                smoothed = previous + self.config.smoothing_alpha * (bounded - previous)
                if volatility_shock:
                    smoothed = max(previous, smoothed, bounded)
                bounded = min(maximum, max(minimum, smoothed))
            return SpreadEstimate(
                applied_half_spread=bounded,
                unclamped_half_spread=raw,
                base_component=base,
                volatility_component=volatility_component,
                inventory_component=inventory_component,
                transaction_cost_component=fee_component,
                toxicity_component=toxicity_component,
                volatility_shock=volatility_shock,
                fees_included=fees is not None,
            )
