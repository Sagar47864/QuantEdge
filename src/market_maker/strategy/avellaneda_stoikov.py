"""Avellaneda–Stoikov-inspired reservation and half-spread calculation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math

from .models import StrategyInputError, as_decimal, finite_float, require_positive


class PricingError(StrategyInputError):
    """Raised when model inputs cannot produce a finite positive quote center."""


@dataclass(frozen=True, slots=True)
class AvellanedaStoikovConfig:
    """Development defaults; values are not fitted to tournament data.

    Stage 1 volatility is a relative log-return standard deviation per book
    update. It is scaled by price and ``volatility_scale`` to form sigma in
    price units per square-root update. ``trading_horizon_updates`` and the
    supplied remaining horizon use update-count units. Gamma and k therefore
    require calibration in consistent price/inventory units.
    """

    risk_aversion: float = 0.01
    arrival_sensitivity: float = 100.0
    trading_horizon_updates: float = 100.0
    volatility_scale: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "risk_aversion",
            finite_float(self.risk_aversion, "risk_aversion", allow_negative=False, allow_zero=False),
        )
        object.__setattr__(
            self,
            "arrival_sensitivity",
            finite_float(
                self.arrival_sensitivity, "arrival_sensitivity", allow_negative=False, allow_zero=False
            ),
        )
        object.__setattr__(
            self,
            "trading_horizon_updates",
            finite_float(
                self.trading_horizon_updates,
                "trading_horizon_updates",
                allow_negative=False,
                allow_zero=False,
            ),
        )
        object.__setattr__(
            self,
            "volatility_scale",
            finite_float(self.volatility_scale, "volatility_scale", allow_negative=False),
        )


@dataclass(frozen=True, slots=True)
class StoikovPrices:
    reservation_price: Decimal
    half_spread: Decimal
    sigma_price: float
    remaining_horizon_updates: float
    inventory_adjustment: Decimal
    variance_half_spread: Decimal
    arrival_half_spread: Decimal


class AvellanedaStoikovPricer:
    def __init__(self, config: AvellanedaStoikovConfig | None = None) -> None:
        self.config = config or AvellanedaStoikovConfig()

    def calculate(
        self,
        fair_value: Decimal,
        inventory: Decimal,
        relative_volatility: float,
        remaining_horizon_updates: float | None = None,
    ) -> StoikovPrices:
        fair_value = require_positive(as_decimal(fair_value, "fair_value"), "fair_value")
        inventory = as_decimal(inventory, "inventory")
        relative_volatility = finite_float(
            relative_volatility, "relative_volatility", allow_negative=False
        )
        tau = (
            self.config.trading_horizon_updates
            if remaining_horizon_updates is None
            else finite_float(remaining_horizon_updates, "remaining_horizon_updates")
        )
        if tau < 0 or tau > self.config.trading_horizon_updates:
            raise PricingError("remaining horizon must be within the configured trading horizon")

        fair_float = self._to_finite_float(fair_value, "fair_value")
        inventory_float = self._to_finite_float(inventory, "inventory")
        sigma_price = fair_float * relative_volatility * self.config.volatility_scale
        if not math.isfinite(sigma_price):
            raise PricingError("scaled volatility is outside the supported numeric range")

        variance_time = sigma_price * sigma_price * tau
        risk_adjustment_float = inventory_float * self.config.risk_aversion * variance_time
        variance_half_spread_float = 0.5 * self.config.risk_aversion * variance_time
        arrival_half_spread_float = self._arrival_half_spread()
        half_spread_float = variance_half_spread_float + arrival_half_spread_float
        reservation_float = fair_float - risk_adjustment_float
        if not all(
            math.isfinite(value)
            for value in (
                variance_time,
                risk_adjustment_float,
                variance_half_spread_float,
                arrival_half_spread_float,
                half_spread_float,
                reservation_float,
            )
        ):
            raise PricingError("Avellaneda–Stoikov output is outside the supported numeric range")
        if reservation_float <= 0 or half_spread_float <= 0:
            raise PricingError("model produced a nonpositive reservation price or half-spread")

        reservation_price = Decimal(str(reservation_float))
        inventory_adjustment = Decimal(str(-risk_adjustment_float))
        variance_half_spread = Decimal(str(variance_half_spread_float))
        arrival_half_spread = Decimal(str(arrival_half_spread_float))
        return StoikovPrices(
            reservation_price=reservation_price,
            half_spread=Decimal(str(half_spread_float)),
            sigma_price=sigma_price,
            remaining_horizon_updates=tau,
            inventory_adjustment=inventory_adjustment,
            variance_half_spread=variance_half_spread,
            arrival_half_spread=arrival_half_spread,
        )

    def _arrival_half_spread(self) -> float:
        gamma = self.config.risk_aversion
        sensitivity = self.config.arrival_sensitivity
        ratio = gamma / sensitivity
        if not math.isfinite(ratio):
            result = (math.log(gamma) - math.log(sensitivity)) / gamma
        elif ratio < 1e-8:
            # Series form avoids loss of relative precision as gamma/k -> 0.
            result = (1.0 / sensitivity) * (1.0 - ratio / 2.0 + ratio * ratio / 3.0)
        else:
            result = math.log1p(ratio) / gamma
        if not math.isfinite(result) or result <= 0:
            raise PricingError("arrival component is outside the supported numeric range")
        return result

    @staticmethod
    def _to_finite_float(value: Decimal, name: str) -> float:
        try:
            result = float(value)
        except OverflowError as exc:
            raise PricingError(f"{name} is outside the supported numeric range") from exc
        if not math.isfinite(result):
            raise PricingError(f"{name} is outside the supported numeric range")
        return result
