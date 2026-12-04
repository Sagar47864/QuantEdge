from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import math
import unittest

from hypothesis import given, settings, strategies as st

from market_maker.market import BookLevel, BookSnapshot, MarketStateCalculator
from market_maker.strategy import (
    ExposureState,
    FairValueConfig,
    FairValueEstimator,
    InstrumentRules,
    InventoryPricer,
    InventoryPricingConfig,
    OrderSizer,
    OrderSizingConfig,
    QuoteGenerator,
    QuoteRequest,
    QuoteStrategyConfig,
    SpreadOptimizerConfig,
    AdaptiveSpreadOptimizer,
)


PROPERTY_SETTINGS = settings(max_examples=50, derandomize=True, deadline=None)


def price_from_ticks(ticks: int) -> Decimal:
    return Decimal(ticks) / Decimal(100)


def book_from_inputs(
    timestamp: int, bid_ticks: int, spread_ticks: int, bid_qty: int, ask_qty: int
) -> BookSnapshot:
    return BookSnapshot(
        timestamp_ns=timestamp,
        bids=(BookLevel(price_from_ticks(bid_ticks), bid_qty),),
        asks=(BookLevel(price_from_ticks(bid_ticks + spread_ticks), ask_qty),),
    )


def baseline_config() -> QuoteStrategyConfig:
    return QuoteStrategyConfig(
        maximum_inventory=Decimal("10"),
        fair_value=FairValueConfig(),
        spread=SpreadOptimizerConfig(
            base_half_spread_fraction=Decimal("0.0002"),
            minimum_half_spread_fraction=Decimal("0.0001"),
            maximum_half_spread_fraction=Decimal("0.05"),
            volatility_multiplier=Decimal("1"),
            smoothing_alpha=Decimal("1"),
        ),
        sizing=OrderSizingConfig(
            base_order_size=Decimal("2"), maximum_order_size=Decimal("2")
        ),
    )


class StrategyPropertyTests(unittest.TestCase):
    @PROPERTY_SETTINGS
    @given(
        bid_ticks=st.integers(min_value=1000, max_value=100000),
        spread_ticks=st.integers(min_value=1, max_value=1000),
        bid_qty=st.integers(min_value=1, max_value=10000),
        ask_qty=st.integers(min_value=1, max_value=10000),
        momentum=st.floats(min_value=-1, max_value=1, allow_nan=False, allow_infinity=False),
        volatility=st.floats(min_value=0, max_value=0.1, allow_nan=False, allow_infinity=False),
    )
    def test_fair_value_is_finite_and_deviation_bounded(
        self, bid_ticks, spread_ticks, bid_qty, ask_qty, momentum, volatility
    ) -> None:
        book = book_from_inputs(1, bid_ticks, spread_ticks, bid_qty, ask_qty)
        state = MarketStateCalculator().update(book)
        state = replace(
            state,
            momentum=momentum,
            momentum_observations=state.momentum_window,
            ewma_volatility=volatility,
        )
        estimate = FairValueEstimator(
            FairValueConfig(maximum_deviation_fraction=Decimal("0.02"))
        ).estimate(book, state)
        self.assertTrue(estimate.fair_value.is_finite())
        self.assertLessEqual(
            abs(estimate.fair_value - estimate.mid_price), estimate.mid_price * Decimal("0.02")
        )

    @PROPERTY_SETTINGS
    @given(inventory=st.integers(min_value=-10, max_value=10))
    def test_inventory_sign_never_skews_toward_more_exposure(self, inventory: int) -> None:
        pricer = InventoryPricer(
            InventoryPricingConfig(inventory_penalty_fraction=Decimal("0.01"))
        )
        neutral = pricer.adjust(Decimal("100"), Decimal("100"), Decimal(0), Decimal("10"))
        adjusted = pricer.adjust(
            Decimal("100"), Decimal("100"), Decimal(inventory), Decimal("10")
        )
        if inventory > 0:
            self.assertLessEqual(adjusted.bid_center, neutral.bid_center)
        elif inventory < 0:
            self.assertGreaterEqual(adjusted.ask_center, neutral.ask_center)

    @PROPERTY_SETTINGS
    @given(
        low_vol=st.floats(min_value=0, max_value=0.1, allow_nan=False, allow_infinity=False),
        high_vol=st.floats(min_value=0, max_value=0.1, allow_nan=False, allow_infinity=False),
    )
    def test_higher_volatility_never_narrows_volatility_component(
        self, low_vol: float, high_vol: float
    ) -> None:
        low_vol, high_vol = sorted((low_vol, high_vol))
        optimizer = AdaptiveSpreadOptimizer(
            SpreadOptimizerConfig(
                base_half_spread_fraction=Decimal("0.001"),
                minimum_half_spread_fraction=Decimal("0.001"),
                maximum_half_spread_fraction=Decimal("0.9"),
                volatility_multiplier=Decimal("2"),
            )
        )
        low = optimizer.calculate(Decimal("100"), Decimal(0), low_vol, Decimal(0))
        high = optimizer.calculate(Decimal("100"), Decimal(0), high_vol, Decimal(0))
        self.assertGreaterEqual(high.volatility_component, low.volatility_component)

    @PROPERTY_SETTINGS
    @given(
        inventory=st.integers(min_value=-10, max_value=10),
        working_bid=st.integers(min_value=0, max_value=10),
        working_ask=st.integers(min_value=0, max_value=10),
    )
    def test_sizing_never_exceeds_known_position_capacity(
        self, inventory: int, working_bid: int, working_ask: int
    ) -> None:
        maximum = Decimal("10")
        exposure = ExposureState(
            Decimal(inventory), Decimal(working_bid), Decimal(working_ask)
        )
        sizes = OrderSizer(
            OrderSizingConfig(
                base_order_size=Decimal("5"), maximum_order_size=Decimal("5")
            )
        ).calculate(exposure, maximum, Decimal(0), Decimal(1))
        self.assertGreaterEqual(sizes.bid_quantity, 0)
        self.assertGreaterEqual(sizes.ask_quantity, 0)
        upper_exposure = inventory + working_bid
        lower_exposure = inventory - working_ask
        if upper_exposure <= maximum:
            self.assertLessEqual(upper_exposure + sizes.bid_quantity, maximum)
        else:
            self.assertEqual(sizes.bid_quantity, 0)
        if lower_exposure >= -maximum:
            self.assertGreaterEqual(lower_exposure - sizes.ask_quantity, -maximum)
        else:
            self.assertEqual(sizes.ask_quantity, 0)
        self.assertLessEqual(sizes.bid_quantity, Decimal("5"))
        self.assertLessEqual(sizes.ask_quantity, Decimal("5"))

    @PROPERTY_SETTINGS
    @given(
        bid_ticks=st.integers(min_value=1000, max_value=100000),
        spread_ticks=st.integers(min_value=1, max_value=1000),
        bid_qty=st.integers(min_value=1, max_value=100),
        ask_qty=st.integers(min_value=1, max_value=100),
        inventory=st.integers(min_value=-10, max_value=10),
    )
    def test_valid_quote_properties_and_replay_determinism(
        self, bid_ticks, spread_ticks, bid_qty, ask_qty, inventory
    ) -> None:
        book = book_from_inputs(7, bid_ticks, spread_ticks, bid_qty, ask_qty)
        market_state = MarketStateCalculator().update(book)
        request = QuoteRequest(
            snapshot=book,
            market_state=market_state,
            exposure=ExposureState(Decimal(inventory), Decimal(0), Decimal(0)),
            instrument_rules=InstrumentRules(Decimal("0.01"), Decimal("0.1")),
        )
        engine = QuoteGenerator(baseline_config())
        decision = engine.generate(request)
        self.assertEqual(decision, engine.generate(request))
        if not decision.is_quoting:
            return
        if decision.bid_price is not None and decision.ask_price is not None:
            self.assertLess(decision.bid_price, decision.ask_price)
        for quote_price in (decision.bid_price, decision.ask_price):
            if quote_price is not None:
                self.assertEqual(quote_price % Decimal("0.01"), 0)
        for quantity in (decision.bid_quantity, decision.ask_quantity):
            self.assertGreaterEqual(quantity, 0)
            self.assertLessEqual(quantity, Decimal("2"))
            self.assertEqual(quantity % Decimal("0.1"), 0)
        self.assertTrue(math.isfinite(float(decision.fair_value)))
