"""Exchange-independent orchestration from market state to quote intent."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import MAX_PREC, Decimal, DecimalException, localcontext
import math

from ..market.market_data import BookSnapshot, MarketDataError
from ..market.market_state import MarketState
from .avellaneda_stoikov import (
    AvellanedaStoikovConfig,
    AvellanedaStoikovPricer,
    PricingError,
)
from .fair_value import FairValueConfig, FairValueEstimate, FairValueEstimator
from .inventory_pricing import InventoryPricer, InventoryPricingConfig
from .models import (
    ExposureState,
    InstrumentRules,
    NonQuoteReason,
    QuoteRequest,
    StrategyInputError,
    TradingDecision,
    as_decimal,
    ceil_to_step,
    floor_to_step,
    require_positive,
)
from .order_sizing import OrderSizer, OrderSizingConfig
from .spread_optimizer import AdaptiveSpreadOptimizer, SpreadOptimizerConfig


@dataclass(frozen=True, slots=True)
class QuoteStrategyConfig:
    """Strategy defaults are for development, not tournament calibration."""

    maximum_inventory: Decimal = Decimal("10")
    target_inventory: Decimal = Decimal("0")
    fair_value: FairValueConfig = field(default_factory=FairValueConfig)
    avellaneda_stoikov: AvellanedaStoikovConfig = field(
        default_factory=AvellanedaStoikovConfig
    )
    inventory_pricing: InventoryPricingConfig = field(default_factory=InventoryPricingConfig)
    spread: SpreadOptimizerConfig = field(default_factory=SpreadOptimizerConfig)
    sizing: OrderSizingConfig = field(default_factory=OrderSizingConfig)
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        maximum = require_positive(
            as_decimal(self.maximum_inventory, "maximum_inventory"), "maximum_inventory"
        )
        target = as_decimal(self.target_inventory, "target_inventory")
        if target < -maximum or target > maximum:
            raise StrategyInputError("target_inventory must be within maximum_inventory")
        object.__setattr__(self, "maximum_inventory", maximum)
        object.__setattr__(self, "target_inventory", target)
        if isinstance(self.decimal_precision, bool) or not isinstance(self.decimal_precision, int) or self.decimal_precision < 1:
            raise StrategyInputError("decimal_precision must be a positive integer")
        if self.decimal_precision > MAX_PREC:
            raise StrategyInputError("decimal_precision exceeds the Decimal implementation limit")
        components = (
            self.fair_value,
            self.avellaneda_stoikov,
            self.inventory_pricing,
            self.spread,
            self.sizing,
        )
        if not all(
            isinstance(component, expected)
            for component, expected in zip(
                components,
                (
                    FairValueConfig,
                    AvellanedaStoikovConfig,
                    InventoryPricingConfig,
                    SpreadOptimizerConfig,
                    OrderSizingConfig,
                ),
            )
        ):
            raise StrategyInputError("all strategy component configurations must be valid configs")


class QuoteGenerator:
    """Pure quote orchestrator; state such as previous spread is explicit input."""

    def __init__(self, config: QuoteStrategyConfig | None = None) -> None:
        self.config = config or QuoteStrategyConfig()
        self.fair_value_estimator = FairValueEstimator(self.config.fair_value)
        self.stoikov_pricer = AvellanedaStoikovPricer(self.config.avellaneda_stoikov)
        self.inventory_pricer = InventoryPricer(self.config.inventory_pricing)
        self.spread_optimizer = AdaptiveSpreadOptimizer(self.config.spread)
        self.order_sizer = OrderSizer(self.config.sizing)

    def generate(self, request: QuoteRequest) -> TradingDecision:
        if not isinstance(request, QuoteRequest):
            raise TypeError("request must be a QuoteRequest")
        snapshot = request.snapshot
        if snapshot is None:
            return self._no_quote(None, NonQuoteReason.MISSING_MARKET_DATA)
        if not isinstance(snapshot, BookSnapshot):
            return self._no_quote(None, NonQuoteReason.INVALID_MARKET_DATA)
        if request.market_state is not None and not isinstance(request.market_state, MarketState):
            return self._no_quote(snapshot, NonQuoteReason.INVALID_NUMERIC_INPUT)
        state = request.market_state
        if state is not None and state.timestamp_ns != snapshot.timestamp_ns:
            return self._no_quote(snapshot, NonQuoteReason.MARKET_STATE_MISMATCH)
        rules = request.instrument_rules
        if not isinstance(rules, InstrumentRules):
            return self._no_quote(snapshot, NonQuoteReason.MISSING_INSTRUMENT_RULES)
        exposure = request.exposure
        if not isinstance(exposure, ExposureState) or not exposure.is_complete:
            return self._no_quote(snapshot, NonQuoteReason.INCOMPLETE_EXPOSURE)

        signals: FairValueEstimate | None = None
        spread_components: tuple[tuple[str, Decimal], ...] = ()
        try:
            with localcontext() as context:
                context.prec = self.config.decimal_precision
                signals = self.fair_value_estimator.estimate(snapshot, state)
                relative_volatility = 0.0 if state is None else state.ewma_volatility
                volatility_shock = False if state is None else state.volatility_shock
                stoikov = self.stoikov_pricer.calculate(
                    signals.fair_value,
                    exposure.inventory - self.config.target_inventory,
                    relative_volatility,
                    request.remaining_horizon_updates,
                )
                inventory_price = self.inventory_pricer.adjust(
                    stoikov.reservation_price,
                    signals.fair_value,
                    exposure.inventory,
                    self.config.maximum_inventory,
                    self.config.target_inventory,
                )
                spread = self.spread_optimizer.calculate(
                    signals.fair_value,
                    stoikov.half_spread,
                    relative_volatility,
                    inventory_price.normalized_inventory,
                    volatility_shock=volatility_shock,
                    fee_fraction_per_side=request.fee_fraction_per_side,
                    toxicity_fraction_per_side=request.toxicity_fraction_per_side,
                    previous_half_spread=request.previous_half_spread,
                )
                sizes = self.order_sizer.calculate(
                    exposure,
                    self.config.maximum_inventory,
                    self.config.target_inventory,
                    rules.lot_size,
                )
                spread_components = (
                    ("base_and_theoretical", spread.base_component),
                    ("volatility", spread.volatility_component),
                    ("inventory", spread.inventory_component),
                    ("transaction_cost", spread.transaction_cost_component),
                    ("toxicity", spread.toxicity_component),
                )
                if sizes.bid_quantity == 0 and sizes.ask_quantity == 0:
                    return self._no_quote(
                        snapshot,
                        NonQuoteReason.NO_POSITION_CAPACITY,
                        signals=signals,
                        reservation_price=inventory_price.reservation_price,
                        half_spread=spread.applied_half_spread,
                        spread_components=spread_components,
                    )

                bid_price, bid_quantity = self._bid_quote(
                    snapshot,
                    rules,
                    inventory_price.bid_center,
                    spread.applied_half_spread,
                    sizes.bid_quantity,
                )
                ask_price, ask_quantity = self._ask_quote(
                    snapshot,
                    rules,
                    inventory_price.ask_center,
                    spread.applied_half_spread,
                    sizes.ask_quantity,
                )
                if bid_price is None and ask_price is None:
                    return self._no_quote(
                        snapshot,
                        NonQuoteReason.NO_VALID_QUOTES,
                        signals=signals,
                        reservation_price=inventory_price.reservation_price,
                        half_spread=spread.applied_half_spread,
                        spread_components=spread_components,
                    )
                if bid_price is not None and ask_price is not None and bid_price >= ask_price:
                    return self._no_quote(
                        snapshot,
                        NonQuoteReason.NO_VALID_QUOTES,
                        signals=signals,
                        reservation_price=inventory_price.reservation_price,
                        half_spread=spread.applied_half_spread,
                        spread_components=spread_components,
                    )
                return TradingDecision(
                    timestamp_ns=snapshot.timestamp_ns,
                    bid_price=bid_price,
                    ask_price=ask_price,
                    bid_quantity=bid_quantity,
                    ask_quantity=ask_quantity,
                    fair_value=signals.fair_value,
                    reservation_price=inventory_price.reservation_price,
                    applied_half_spread=spread.applied_half_spread,
                    signals=signals,
                    spread_components=spread_components,
                )
        except PricingError as exc:
            return self._no_quote(
                snapshot,
                NonQuoteReason.INVALID_PRICING,
                diagnostic=str(exc),
                signals=signals,
                spread_components=spread_components,
            )
        except (StrategyInputError, MarketDataError, DecimalException, OverflowError, ValueError) as exc:
            return self._no_quote(
                snapshot,
                NonQuoteReason.INVALID_NUMERIC_INPUT,
                diagnostic=str(exc),
                signals=signals,
                spread_components=spread_components,
            )

    def _bid_quote(
        self,
        snapshot: BookSnapshot,
        rules: InstrumentRules,
        center: Decimal,
        half_spread: Decimal,
        quantity: Decimal,
    ) -> tuple[Decimal | None, Decimal]:
        if quantity <= 0:
            return None, Decimal(0)
        raw_bid = floor_to_step(
            center - half_spread, rules.tick_size, self.config.decimal_precision
        )
        passive_limit = floor_to_step(
            snapshot.asks[0].price - rules.tick_size,
            rules.tick_size,
            self.config.decimal_precision,
        )
        price = min(raw_bid, passive_limit)
        if price <= 0:
            return None, Decimal(0)
        return price, quantity

    def _ask_quote(
        self,
        snapshot: BookSnapshot,
        rules: InstrumentRules,
        center: Decimal,
        half_spread: Decimal,
        quantity: Decimal,
    ) -> tuple[Decimal | None, Decimal]:
        if quantity <= 0:
            return None, Decimal(0)
        raw_ask = ceil_to_step(
            center + half_spread, rules.tick_size, self.config.decimal_precision
        )
        passive_minimum = ceil_to_step(
            snapshot.bids[0].price + rules.tick_size,
            rules.tick_size,
            self.config.decimal_precision,
        )
        return max(raw_ask, passive_minimum), quantity

    @staticmethod
    def _no_quote(
        snapshot: BookSnapshot | None,
        reason: NonQuoteReason,
        *,
        diagnostic: str | None = None,
        signals: FairValueEstimate | None = None,
        reservation_price: Decimal | None = None,
        half_spread: Decimal | None = None,
        spread_components: tuple[tuple[str, Decimal], ...] = (),
    ) -> TradingDecision:
        return TradingDecision(
            timestamp_ns=None if snapshot is None else snapshot.timestamp_ns,
            bid_price=None,
            ask_price=None,
            bid_quantity=Decimal(0),
            ask_quantity=Decimal(0),
            fair_value=None if signals is None else signals.fair_value,
            reservation_price=reservation_price,
            applied_half_spread=half_spread,
            signals=signals,
            no_quote_reason=reason,
            diagnostic=diagnostic,
            spread_components=spread_components,
        )
