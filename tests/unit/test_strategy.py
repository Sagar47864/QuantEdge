from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import unittest

from market_maker.market import (
    BookLevel,
    BookSnapshot,
    MarketDataError,
    MarketState,
    MarketStateCalculator,
)
from market_maker.strategy import (
    AdaptiveSpreadOptimizer,
    AvellanedaStoikovConfig,
    AvellanedaStoikovPricer,
    ExposureState,
    FairValueConfig,
    FairValueEstimator,
    InstrumentRules,
    InventoryPricer,
    InventoryPricingConfig,
    NonQuoteReason,
    OrderSizer,
    OrderSizingConfig,
    PricingError,
    QuoteGenerator,
    QuoteRequest,
    QuoteStrategyConfig,
    SpreadOptimizerConfig,
    StrategyInputError,
)
from market_maker.strategy.models import ceil_to_step, floor_to_step


def price(ticks: int) -> Decimal:
    return Decimal(ticks) / Decimal(100)


def snapshot(
    timestamp: int = 1,
    *,
    bid_ticks: int = 9999,
    ask_ticks: int = 10001,
    bid_quantity: int | Decimal = 5,
    ask_quantity: int | Decimal = 5,
) -> BookSnapshot:
    return BookSnapshot(
        timestamp_ns=timestamp,
        bids=(BookLevel(price(bid_ticks), bid_quantity),),
        asks=(BookLevel(price(ask_ticks), ask_quantity),),
    )


def state_for(book: BookSnapshot) -> MarketState:
    return MarketStateCalculator().update(book)


def exposure(inventory: str = "0", bids: str = "0", asks: str = "0") -> ExposureState:
    return ExposureState(Decimal(inventory), Decimal(bids), Decimal(asks))


def default_rules() -> InstrumentRules:
    return InstrumentRules(Decimal("0.01"), Decimal("0.1"))


_AUTO_STATE = object()


def quote_config(**overrides) -> QuoteStrategyConfig:
    values = {
        "maximum_inventory": Decimal("10"),
        "target_inventory": Decimal("0"),
        "fair_value": FairValueConfig(),
        "avellaneda_stoikov": AvellanedaStoikovConfig(
            risk_aversion=0.01,
            arrival_sensitivity=1_000_000_000.0,
            trading_horizon_updates=20,
        ),
        "inventory_pricing": InventoryPricingConfig(
            inventory_penalty_fraction=Decimal("0.001"),
            maximum_adjustment_fraction=Decimal("0.02"),
        ),
        "spread": SpreadOptimizerConfig(
            base_half_spread_fraction=Decimal("0.0002"),
            minimum_half_spread_fraction=Decimal("0.0001"),
            maximum_half_spread_fraction=Decimal("0.05"),
            volatility_multiplier=Decimal("0.5"),
            inventory_spread_fraction=Decimal("0.0001"),
            smoothing_alpha=Decimal("1"),
        ),
        "sizing": OrderSizingConfig(
            base_order_size=Decimal("1"), maximum_order_size=Decimal("2")
        ),
    }
    values.update(overrides)
    return QuoteStrategyConfig(**values)


class FairValueTests(unittest.TestCase):
    def test_symmetric_book_fair_value_is_mid(self) -> None:
        book = snapshot()
        estimate = FairValueEstimator().estimate(book, state_for(book))
        self.assertEqual(estimate.fair_value, Decimal("100"))
        self.assertEqual(estimate.microprice_adjustment, 0)
        self.assertEqual(estimate.imbalance_adjustment, 0)

    def test_bid_and_ask_depth_move_microprice_in_expected_direction(self) -> None:
        bid_heavy = snapshot(bid_quantity=9, ask_quantity=1)
        ask_heavy = snapshot(bid_quantity=1, ask_quantity=9)
        estimator = FairValueEstimator()
        bid_estimate = estimator.estimate(bid_heavy, state_for(bid_heavy))
        ask_estimate = estimator.estimate(ask_heavy, state_for(ask_heavy))
        self.assertGreater(bid_estimate.microprice, bid_estimate.mid_price)
        self.assertGreater(bid_estimate.fair_value, bid_estimate.mid_price)
        self.assertLess(ask_estimate.microprice, ask_estimate.mid_price)
        self.assertLess(ask_estimate.fair_value, ask_estimate.mid_price)

    def test_missing_state_falls_back_to_mid_only(self) -> None:
        estimate = FairValueEstimator().estimate(snapshot(), None)
        self.assertEqual(estimate.fair_value, estimate.mid_price)
        self.assertIsNone(estimate.microprice)
        self.assertFalse(estimate.momentum_used)

    def test_insufficient_momentum_history_is_not_used(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(snapshot(1))
        next_book = snapshot(2, bid_ticks=10000, ask_ticks=10002)
        state = calculator.update(next_book)
        estimate = FairValueEstimator(
            FairValueConfig(minimum_momentum_observations=2)
        ).estimate(next_book, state)
        self.assertEqual(state.momentum_observations, 1)
        self.assertFalse(estimate.momentum_used)
        self.assertIsNone(estimate.momentum)

    def test_fair_value_deviation_is_bounded(self) -> None:
        book = snapshot(bid_quantity=10, ask_quantity=1)
        state = replace(
            state_for(book),
            momentum=1000.0,
            momentum_observations=5,
        )
        estimate = FairValueEstimator().estimate(book, state)
        self.assertLessEqual(abs(estimate.fair_value - estimate.mid_price), Decimal("2"))

    def test_rejects_mismatched_market_state(self) -> None:
        with self.assertRaises(StrategyInputError):
            FairValueEstimator().estimate(snapshot(2), state_for(snapshot(1)))

    def test_zero_volume_is_rejected_before_fair_value_calculation(self) -> None:
        with self.assertRaises(MarketDataError):
            snapshot(bid_quantity=0)


class AvellanedaStoikovTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pricer = AvellanedaStoikovPricer(
            AvellanedaStoikovConfig(
                risk_aversion=0.1,
                arrival_sensitivity=10.0,
                trading_horizon_updates=10,
            )
        )

    def test_inventory_reservation_skews_against_position(self) -> None:
        fair = Decimal("100")
        neutral = self.pricer.calculate(fair, Decimal(0), 0.02)
        long = self.pricer.calculate(fair, Decimal(5), 0.02)
        short = self.pricer.calculate(fair, Decimal(-5), 0.02)
        self.assertEqual(neutral.reservation_price, fair)
        self.assertLess(long.reservation_price, fair)
        self.assertGreater(short.reservation_price, fair)

    def test_zero_volatility_and_zero_horizon_are_supported(self) -> None:
        result = self.pricer.calculate(Decimal("100"), Decimal("7"), 0.0, 0.0)
        self.assertEqual(result.reservation_price, Decimal("100.0"))
        self.assertEqual(result.variance_half_spread, 0)
        self.assertGreater(result.arrival_half_spread, 0)

    def test_higher_volatility_widens_the_theoretical_half_spread(self) -> None:
        low = self.pricer.calculate(Decimal("100"), Decimal(0), 0.01)
        high = self.pricer.calculate(Decimal("100"), Decimal(0), 0.10)
        self.assertGreater(high.half_spread, low.half_spread)

    def test_small_gamma_uses_stable_arrival_limit(self) -> None:
        pricer = AvellanedaStoikovPricer(
            AvellanedaStoikovConfig(
                risk_aversion=1e-12,
                arrival_sensitivity=100.0,
                trading_horizon_updates=1,
            )
        )
        result = pricer.calculate(Decimal("100"), Decimal(0), 0.0)
        self.assertAlmostEqual(float(result.arrival_half_spread), 0.01, places=8)

    def test_invalid_model_parameters_and_inputs_fail_closed(self) -> None:
        for gamma, k in ((0.0, 1.0), (-1.0, 1.0), (1.0, 0.0), (1.0, -1.0)):
            with self.subTest(gamma=gamma, k=k), self.assertRaises(StrategyInputError):
                AvellanedaStoikovConfig(risk_aversion=gamma, arrival_sensitivity=k)
        with self.assertRaises(StrategyInputError):
            self.pricer.calculate(Decimal("100"), Decimal(0), -0.1)
        with self.assertRaises(PricingError):
            self.pricer.calculate(Decimal("100"), Decimal(0), 0.1, 11)

    def test_extreme_position_never_returns_nonpositive_reservation(self) -> None:
        with self.assertRaises(PricingError):
            self.pricer.calculate(Decimal("1"), Decimal("1e100"), 1.0)


class InventoryPricingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pricer = InventoryPricer(
            InventoryPricingConfig(
                inventory_penalty_fraction=Decimal("0.01"),
                bid_sensitivity=Decimal("1.5"),
                ask_sensitivity=Decimal("0.5"),
            )
        )

    def test_long_inventory_lowers_both_centers_asymmetrically(self) -> None:
        zero = self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal(0), Decimal("10"))
        long = self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal("5"), Decimal("10"))
        self.assertLess(long.bid_center, zero.bid_center)
        self.assertLess(long.ask_center, zero.ask_center)
        self.assertNotEqual(long.bid_adjustment, long.ask_adjustment)

    def test_short_inventory_raises_centers_and_maximums_are_bounded(self) -> None:
        zero = self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal(0), Decimal("10"))
        short = self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal("-10"), Decimal("10"))
        outside = self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal("-100"), Decimal("10"))
        self.assertGreater(short.bid_center, zero.bid_center)
        self.assertGreater(short.ask_center, zero.ask_center)
        self.assertEqual(outside.normalized_inventory, Decimal(-1))
        self.assertLessEqual(abs(outside.reservation_price - Decimal("100")), Decimal("2"))

    def test_target_inventory_has_no_adjustment(self) -> None:
        result = self.pricer.adjust(
            Decimal("100"), Decimal("100"), Decimal("4"), Decimal("10"), Decimal("4")
        )
        self.assertEqual(result.normalized_inventory, 0)
        self.assertEqual(result.reservation_price, Decimal("100"))

    def test_rejects_target_outside_limits(self) -> None:
        with self.assertRaises(StrategyInputError):
            self.pricer.adjust(Decimal("100"), Decimal("100"), Decimal(0), Decimal("10"), Decimal("11"))

    def test_asymmetric_sensitivities_cannot_exceed_adjustment_bound(self) -> None:
        pricer = InventoryPricer(
            InventoryPricingConfig(
                inventory_penalty_fraction=Decimal("0.5"),
                maximum_adjustment_fraction=Decimal("0.02"),
                bid_sensitivity=Decimal("10"),
                ask_sensitivity=Decimal("10"),
            )
        )
        result = pricer.adjust(Decimal("100"), Decimal("100"), Decimal("10"), Decimal("10"))
        self.assertLessEqual(abs(result.bid_adjustment), Decimal("2"))
        self.assertLessEqual(abs(result.ask_adjustment), Decimal("2"))


class SpreadOptimizerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.optimizer = AdaptiveSpreadOptimizer(
            SpreadOptimizerConfig(
                base_half_spread_fraction=Decimal("0.001"),
                minimum_half_spread_fraction=Decimal("0.001"),
                maximum_half_spread_fraction=Decimal("0.05"),
                volatility_multiplier=Decimal("2"),
                inventory_spread_fraction=Decimal("0.002"),
                volatility_shock_multiplier=Decimal("2"),
                smoothing_alpha=Decimal("0.5"),
            )
        )

    def test_volatility_component_is_monotone(self) -> None:
        low = self.optimizer.calculate(Decimal("100"), Decimal("0"), 0.01, Decimal(0))
        high = self.optimizer.calculate(Decimal("100"), Decimal("0"), 0.10, Decimal(0))
        self.assertGreater(high.volatility_component, low.volatility_component)
        self.assertGreater(high.applied_half_spread, low.applied_half_spread)

    def test_minimum_maximum_and_shock_boundaries(self) -> None:
        low = self.optimizer.calculate(Decimal("100"), Decimal(0), 0, Decimal(0))
        high = self.optimizer.calculate(Decimal("100"), Decimal(0), 1, Decimal(0))
        shock = self.optimizer.calculate(
            Decimal("100"), Decimal(0), 0, Decimal(0), volatility_shock=True
        )
        self.assertEqual(low.applied_half_spread, Decimal("0.100"))
        self.assertEqual(high.applied_half_spread, Decimal("5.00"))
        self.assertGreaterEqual(shock.applied_half_spread, low.applied_half_spread)

    def test_fees_and_smoothing_are_explicit(self) -> None:
        no_fee = self.optimizer.calculate(Decimal("100"), Decimal(0), 0, Decimal(0))
        fee = self.optimizer.calculate(
            Decimal("100"), Decimal(0), 0, Decimal(0), fee_fraction_per_side=Decimal("0.002")
        )
        smoothed = self.optimizer.calculate(
            Decimal("100"), Decimal(0), 0, Decimal(0), previous_half_spread=Decimal("1")
        )
        self.assertFalse(no_fee.fees_included)
        self.assertTrue(fee.fees_included)
        self.assertGreater(fee.applied_half_spread, no_fee.applied_half_spread)
        self.assertEqual(smoothed.applied_half_spread, Decimal("0.55"))

    def test_configuration_rejects_invalid_bounds(self) -> None:
        with self.assertRaises(StrategyInputError):
            SpreadOptimizerConfig(
                minimum_half_spread_fraction=Decimal("0.1"),
                maximum_half_spread_fraction=Decimal("0.05"),
            )
        with self.assertRaises(StrategyInputError):
            self.optimizer.calculate(Decimal("100"), Decimal(0), 0, Decimal("2"))


class StepRoundingTests(unittest.TestCase):
    def test_large_decimal_steps_round_without_context_loss(self) -> None:
        aligned = Decimal("123456789012345678901234567890")
        unaligned = Decimal("123456789012345678901234567890.04")
        step = Decimal("0.1")

        self.assertEqual(floor_to_step(aligned, step), aligned)
        self.assertEqual(ceil_to_step(aligned, step), aligned)
        self.assertEqual(floor_to_step(unaligned, step), Decimal("123456789012345678901234567890.0"))
        self.assertEqual(ceil_to_step(unaligned, step), Decimal("123456789012345678901234567890.1"))

    def test_negative_step_rounding_uses_mathematical_floor_and_ceil(self) -> None:
        self.assertEqual(floor_to_step(Decimal("-1.01"), Decimal("0.1")), Decimal("-1.1"))
        self.assertEqual(ceil_to_step(Decimal("-1.01"), Decimal("0.1")), Decimal("-1.0"))

    def test_step_rounding_rejects_exponents_outside_supported_domain(self) -> None:
        with self.assertRaises(StrategyInputError):
            floor_to_step(Decimal("1e10001"), Decimal(1))


class OrderSizingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sizer = OrderSizer(
            OrderSizingConfig(base_order_size=Decimal("4"), maximum_order_size=Decimal("5"))
        )

    def test_zero_long_and_short_inventory_change_side_sizes(self) -> None:
        neutral = self.sizer.calculate(exposure(), Decimal("10"), Decimal(0), Decimal(1))
        long = self.sizer.calculate(exposure("5"), Decimal("10"), Decimal(0), Decimal(1))
        short = self.sizer.calculate(exposure("-5"), Decimal("10"), Decimal(0), Decimal(1))
        self.assertEqual((neutral.bid_quantity, neutral.ask_quantity), (Decimal(4), Decimal(4)))
        self.assertLess(long.bid_quantity, neutral.bid_quantity)
        self.assertEqual(long.ask_quantity, neutral.ask_quantity)
        self.assertEqual(short.bid_quantity, neutral.bid_quantity)
        self.assertLess(short.ask_quantity, neutral.ask_quantity)

    def test_capacity_accounts_for_outstanding_orders_and_limits(self) -> None:
        capacity_sizer = OrderSizer(
            OrderSizingConfig(base_order_size=Decimal("5"), maximum_order_size=Decimal("5"))
        )
        result = capacity_sizer.calculate(
            exposure("8", "1", "2"), Decimal("10"), Decimal(0), Decimal(1)
        )
        self.assertEqual(result.remaining_buy_capacity, Decimal(1))
        self.assertEqual(result.bid_quantity, Decimal(1))
        self.assertEqual(result.remaining_sell_capacity, Decimal(16))

    def test_max_inventory_zero_capacity_and_fractional_lot(self) -> None:
        at_max = self.sizer.calculate(exposure("10"), Decimal("10"), Decimal(0), Decimal(1))
        no_sell_capacity = self.sizer.calculate(
            exposure("-10", asks="0"), Decimal("10"), Decimal(0), Decimal(1)
        )
        fractional = self.sizer.calculate(
            exposure("9.5"), Decimal("10"), Decimal(0), Decimal("0.1")
        )
        self.assertEqual(at_max.bid_quantity, 0)
        self.assertGreater(at_max.ask_quantity, 0)
        self.assertEqual(no_sell_capacity.ask_quantity, 0)
        self.assertEqual(fractional.bid_quantity, Decimal("0.2"))
        self.assertEqual(fractional.bid_quantity % Decimal("0.1"), 0)

    def test_incomplete_exposure_fails_conservatively(self) -> None:
        with self.assertRaises(StrategyInputError):
            self.sizer.calculate(
                ExposureState(Decimal(0), None, Decimal(0)),
                Decimal("10"),
                Decimal(0),
                Decimal(1),
            )

    def test_invalid_lot_size_is_rejected(self) -> None:
        with self.assertRaises(StrategyInputError):
            self.sizer.calculate(exposure(), Decimal("10"), Decimal(0), Decimal(0))

    def test_existing_over_capacity_working_orders_allow_no_more_on_that_side(self) -> None:
        result = self.sizer.calculate(
            exposure("-1", asks="10"), Decimal("10"), Decimal(0), Decimal(1)
        )
        self.assertEqual(result.ask_quantity, 0)
        self.assertGreater(result.bid_quantity, 0)

    def test_lot_rounding_never_exceeds_large_order_size(self) -> None:
        order_size = Decimal("123456789012345678901234567890")
        sizer = OrderSizer(
            OrderSizingConfig(base_order_size=order_size, maximum_order_size=order_size)
        )
        result = sizer.calculate(exposure(), order_size, Decimal(0), Decimal("0.1"))
        self.assertEqual(result.bid_quantity, order_size)
        self.assertEqual(result.ask_quantity, order_size)


class QuotingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = QuoteGenerator(quote_config())

    def request(
        self,
        book: BookSnapshot | None = None,
        state: MarketState | None | object = _AUTO_STATE,
        **kwargs,
    ):
        book = snapshot() if book is None else book
        if state is _AUTO_STATE:
            state = state_for(book)
        return QuoteRequest(
            snapshot=book,
            market_state=state,
            exposure=exposure(),
            instrument_rules=default_rules(),
            **kwargs,
        )

    def test_quote_is_tick_lot_compliant_and_passive(self) -> None:
        book = snapshot()
        decision = self.engine.generate(self.request(book))
        self.assertTrue(decision.is_quoting)
        self.assertLess(decision.bid_price, decision.ask_price)
        self.assertEqual(decision.bid_price % Decimal("0.01"), 0)
        self.assertEqual(decision.ask_price % Decimal("0.01"), 0)
        self.assertEqual(decision.bid_quantity % Decimal("0.1"), 0)
        self.assertEqual(decision.ask_quantity % Decimal("0.1"), 0)
        self.assertLess(decision.bid_price, book.asks[0].price)
        self.assertGreater(decision.ask_price, book.bids[0].price)
        self.assertLessEqual(decision.bid_quantity, Decimal("2"))
        self.assertLessEqual(decision.ask_quantity, Decimal("2"))

    def test_missing_market_state_uses_mid_only(self) -> None:
        decision = self.engine.generate(self.request(state=None))
        self.assertTrue(decision.is_quoting)
        self.assertEqual(decision.fair_value, Decimal("100"))
        self.assertIsNone(decision.signals.microprice)

    def test_missing_invalid_and_mismatched_inputs_do_not_quote(self) -> None:
        missing = self.engine.generate(
            QuoteRequest(None, None, exposure(), default_rules())
        )
        invalid = self.engine.generate(
            QuoteRequest("not-a-book", None, exposure(), default_rules())
        )
        mismatch = self.engine.generate(
            self.request(snapshot(2), state_for(snapshot(1)))
        )
        missing_rules = self.engine.generate(
            QuoteRequest(snapshot(), state_for(snapshot()), exposure(), None)
        )
        self.assertEqual(missing.no_quote_reason, NonQuoteReason.MISSING_MARKET_DATA)
        self.assertEqual(invalid.no_quote_reason, NonQuoteReason.INVALID_MARKET_DATA)
        self.assertEqual(mismatch.no_quote_reason, NonQuoteReason.MARKET_STATE_MISMATCH)
        self.assertEqual(missing_rules.no_quote_reason, NonQuoteReason.MISSING_INSTRUMENT_RULES)
        self.assertFalse(any((missing.is_quoting, invalid.is_quoting, mismatch.is_quoting)))

    def test_incomplete_exposure_and_invalid_instrument_rules_fail_closed(self) -> None:
        incomplete = self.engine.generate(
            QuoteRequest(snapshot(), state_for(snapshot()), ExposureState(Decimal(0), None, None), default_rules())
        )
        self.assertEqual(incomplete.no_quote_reason, NonQuoteReason.INCOMPLETE_EXPOSURE)
        with self.assertRaises(StrategyInputError):
            InstrumentRules(Decimal(0), Decimal(1))

    def test_inventory_direction_and_reproducibility(self) -> None:
        book = snapshot()
        state = state_for(book)
        neutral = self.engine.generate(self.request(book, state))
        long = self.engine.generate(
            QuoteRequest(book, state, exposure("5"), default_rules())
        )
        self.assertLess(long.bid_price, neutral.bid_price)
        self.assertEqual(neutral, self.engine.generate(self.request(book, state)))

    def test_target_inventory_is_neutral_to_both_inventory_skews(self) -> None:
        config = quote_config(target_inventory=Decimal("5"))
        engine = QuoteGenerator(config)
        book = snapshot()
        state = state_for(book)
        decision = engine.generate(
            QuoteRequest(book, state, exposure("5"), default_rules())
        )
        self.assertEqual(decision.reservation_price, decision.fair_value)

    def test_extreme_volatility_and_no_capacity_never_emit_invalid_quotes(self) -> None:
        book = snapshot()
        state = replace(state_for(book), ewma_volatility=1e308)
        high_vol = self.engine.generate(self.request(book, state))
        no_capacity = self.engine.generate(
            QuoteRequest(book, state_for(book), exposure("10", "0", "20"), default_rules())
        )
        self.assertFalse(high_vol.is_quoting)
        self.assertEqual(high_vol.no_quote_reason, NonQuoteReason.INVALID_PRICING)
        self.assertFalse(no_capacity.is_quoting)
        self.assertEqual(no_capacity.no_quote_reason, NonQuoteReason.NO_POSITION_CAPACITY)
