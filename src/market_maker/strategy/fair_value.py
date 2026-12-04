"""Price-normalized fair-value estimates from Stage 1 market state."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_PREC, Decimal, localcontext
import math

from ..market.market_data import BookSnapshot
from ..market.market_state import MarketState
from .models import StrategyInputError, as_decimal, finite_float, require_positive


@dataclass(frozen=True, slots=True)
class FairValueConfig:
    """Development defaults; signal weights are not empirically optimized.

    Imbalance is scaled by relative volatility and price. Momentum is already a
    simple return, so multiplying by mid converts it into price units.
    ``momentum_window`` must match the Stage 1 MarketStateCalculator setting.
    """

    microprice_weight: float = 0.5
    imbalance_weight: float = 0.25
    momentum_weight: float = 0.25
    momentum_window: int = 5
    minimum_momentum_observations: int = 1
    maximum_deviation_fraction: Decimal = Decimal("0.02")
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        for name in ("microprice_weight", "imbalance_weight", "momentum_weight"):
            value = finite_float(getattr(self, name), name)
            object.__setattr__(self, name, value)
        for name in ("momentum_window", "minimum_momentum_observations", "decimal_precision"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise StrategyInputError(f"{name} must be a positive integer")
        if self.decimal_precision > MAX_PREC:
            raise StrategyInputError("decimal_precision exceeds the Decimal implementation limit")
        if self.minimum_momentum_observations > self.momentum_window:
            raise StrategyInputError("minimum momentum observations cannot exceed its window")
        max_deviation = require_positive(
            as_decimal(self.maximum_deviation_fraction, "maximum_deviation_fraction"),
            "maximum_deviation_fraction",
            allow_zero=True,
        )
        if max_deviation >= 1:
            raise StrategyInputError("maximum_deviation_fraction must be below one")
        object.__setattr__(self, "maximum_deviation_fraction", max_deviation)


@dataclass(frozen=True, slots=True)
class FairValueEstimate:
    mid_price: Decimal
    fair_value: Decimal
    microprice: Decimal | None
    imbalance: float | None
    momentum: float | None
    relative_volatility: float | None
    momentum_observations: int
    momentum_used: bool
    microprice_adjustment: Decimal
    imbalance_adjustment: Decimal
    momentum_adjustment: Decimal
    raw_adjustment: Decimal
    applied_adjustment: Decimal


class FairValueEstimator:
    def __init__(self, config: FairValueConfig | None = None) -> None:
        self.config = config or FairValueConfig()

    def estimate(
        self, snapshot: BookSnapshot, market_state: MarketState | None
    ) -> FairValueEstimate:
        if not isinstance(snapshot, BookSnapshot):
            raise StrategyInputError("snapshot must be a validated BookSnapshot")
        with localcontext() as context:
            context.prec = self.config.decimal_precision
            mid = require_positive(
                (snapshot.bids[0].price + snapshot.asks[0].price) / Decimal(2),
                "mid_price",
            )
            if market_state is None:
                return self._mid_only(mid)
            if not isinstance(market_state, MarketState):
                raise StrategyInputError("market_state must be a MarketState or None")
            if market_state.timestamp_ns != snapshot.timestamp_ns:
                raise StrategyInputError("market state timestamp does not match its snapshot")
            microprice = require_positive(
                as_decimal(market_state.microprice, "microprice"), "microprice"
            )
            if not snapshot.bids[0].price <= microprice <= snapshot.asks[0].price:
                raise StrategyInputError("microprice must lie within the current best bid and ask")
            imbalance = finite_float(market_state.order_book_imbalance, "imbalance")
            if not -1.0 <= imbalance <= 1.0:
                raise StrategyInputError("order-book imbalance must be between -1 and 1")
            volatility = finite_float(
                market_state.ewma_volatility, "relative_volatility", allow_negative=False
            )
            momentum = finite_float(market_state.momentum, "momentum")
            if (
                isinstance(market_state.momentum_observations, bool)
                or not isinstance(market_state.momentum_observations, int)
                or market_state.momentum_observations < 0
            ):
                raise StrategyInputError("momentum_observations must be nonnegative")
            if (
                isinstance(market_state.momentum_window, bool)
                or not isinstance(market_state.momentum_window, int)
                or market_state.momentum_window < 1
                or market_state.momentum_observations > market_state.momentum_window
            ):
                raise StrategyInputError("market-state momentum window metadata is invalid")
            if not isinstance(market_state.volatility_shock, bool):
                raise StrategyInputError("volatility_shock must be a bool")

            micro_adjustment = Decimal(str(self.config.microprice_weight)) * (
                microprice - mid
            )
            imbalance_adjustment = (
                Decimal(str(self.config.imbalance_weight))
                * mid
                * Decimal(str(volatility))
                * Decimal(str(imbalance))
            )
            momentum_used = (
                market_state.momentum_window == self.config.momentum_window
                and market_state.momentum_observations
                >= self.config.minimum_momentum_observations
            )
            momentum_adjustment = (
                Decimal(str(self.config.momentum_weight))
                * mid
                * Decimal(str(momentum))
                if momentum_used
                else Decimal(0)
            )
            raw_adjustment = micro_adjustment + imbalance_adjustment + momentum_adjustment
            maximum_adjustment = mid * self.config.maximum_deviation_fraction
            applied_adjustment = min(
                maximum_adjustment, max(-maximum_adjustment, raw_adjustment)
            )
            fair_value = require_positive(mid + applied_adjustment, "fair_value")
            if not math.isfinite(float(fair_value)):
                raise StrategyInputError("fair value is outside the supported numeric range")
            return FairValueEstimate(
                mid_price=mid,
                fair_value=fair_value,
                microprice=microprice,
                imbalance=imbalance,
                momentum=momentum if momentum_used else None,
                relative_volatility=volatility,
                momentum_observations=market_state.momentum_observations,
                momentum_used=momentum_used,
                microprice_adjustment=micro_adjustment,
                imbalance_adjustment=imbalance_adjustment,
                momentum_adjustment=momentum_adjustment,
                raw_adjustment=raw_adjustment,
                applied_adjustment=applied_adjustment,
            )

    @staticmethod
    def _mid_only(mid: Decimal) -> FairValueEstimate:
        zero = Decimal(0)
        return FairValueEstimate(
            mid_price=mid,
            fair_value=mid,
            microprice=None,
            imbalance=None,
            momentum=None,
            relative_volatility=None,
            momentum_observations=0,
            momentum_used=False,
            microprice_adjustment=zero,
            imbalance_adjustment=zero,
            momentum_adjustment=zero,
            raw_adjustment=zero,
            applied_adjustment=zero,
        )
