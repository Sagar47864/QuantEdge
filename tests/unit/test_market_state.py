from __future__ import annotations

from decimal import Decimal, getcontext
import math
import unittest

from market_maker.market import BookLevel, BookSnapshot, MarketDataError
from market_maker.market import (
    MarketStateCalculator,
    MarketStateConfig,
    OutOfOrderMarketData,
)


def book(
    timestamp: int,
    bid: str = "99",
    bid_qty: int | Decimal = 5,
    ask: str = "101",
    ask_qty: int | Decimal = 5,
    sequence: int | None = None,
) -> BookSnapshot:
    return BookSnapshot(
        timestamp_ns=timestamp,
        bids=(BookLevel(Decimal(bid), bid_qty),),
        asks=(BookLevel(Decimal(ask), ask_qty),),
        sequence=sequence,
    )


class _FailingOnceCalculator(MarketStateCalculator):
    fail_next_volatility_update = False

    def _update_volatility(
        self, mid: Decimal, timestamp_ns: int
    ) -> tuple[float | None, int, bool]:
        if self.fail_next_volatility_update:
            self.fail_next_volatility_update = False
            raise ArithmeticError("injected calculation failure")
        return super()._update_volatility(mid, timestamp_ns)


class BookSnapshotTests(unittest.TestCase):
    def test_rejects_crossed_or_locked_book(self) -> None:
        with self.assertRaises(MarketDataError):
            book(1, bid="101", ask="101")

    def test_rejects_nonfinite_price_and_bad_depth_order(self) -> None:
        with self.assertRaises(MarketDataError):
            BookLevel(Decimal("NaN"), 1)
        with self.assertRaises(MarketDataError):
            BookSnapshot(
                1,
                (BookLevel(Decimal("99"), 1), BookLevel(Decimal("100"), 1)),
                (BookLevel(Decimal("101"), 1),),
            )

    def test_accepts_fractional_quantity_without_float_conversion(self) -> None:
        level = BookLevel(Decimal("99"), Decimal("0.125"))
        self.assertEqual(level.quantity, Decimal("0.125"))


class MarketStateTests(unittest.TestCase):
    def test_config_rejects_invalid_horizons_and_thresholds(self) -> None:
        with self.assertRaises(ValueError):
            MarketStateConfig(momentum_lookback=0)
        with self.assertRaises(ValueError):
            MarketStateConfig(momentum_lookback=10**400)
        with self.assertRaises(ValueError):
            MarketStateConfig(decimal_precision=0)
        with self.assertRaises(ValueError):
            MarketStateConfig(shock_z_score=float("nan"))
        with self.assertRaises(ValueError):
            MarketStateConfig(shock_z_score=10**400)
        with self.assertRaises(ValueError):
            MarketStateConfig(shock_z_score=True)

    def test_mid_microprice_and_book_imbalance(self) -> None:
        result = MarketStateCalculator().update(book(1, bid_qty=3, ask_qty=1))
        self.assertEqual(result.mid_price, Decimal("100"))
        self.assertEqual(result.microprice, Decimal("100.5"))
        self.assertEqual(result.order_book_imbalance, 0.5)

    def test_decimal_outputs_do_not_depend_on_ambient_context(self) -> None:
        snapshot = book(1, bid="99.99", ask="100.03", bid_qty=3, ask_qty=1)
        original_precision = getcontext().prec
        try:
            getcontext().prec = 2
            low_context_result = MarketStateCalculator().update(snapshot)
            getcontext().prec = 50
            high_context_result = MarketStateCalculator().update(snapshot)
        finally:
            getcontext().prec = original_precision
        self.assertEqual(low_context_result, high_context_result)
        self.assertEqual(low_context_result.mid_price, Decimal("100.01"))

    def test_decimal_overflow_fails_safely_without_advancing_state(self) -> None:
        calculator = MarketStateCalculator()
        reference = MarketStateCalculator()
        first, normal_second = book(1), book(2)
        calculator.update(first)
        reference.update(first)

        with self.assertRaises(MarketDataError):
            calculator.update(book(2, bid="8e999999", ask="9e999999"))

        self.assertEqual(calculator.update(normal_second), reference.update(normal_second))

    def test_order_flow_imbalance_for_best_bid_improvement(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(book(1, bid="99", bid_qty=4, ask="103", ask_qty=4))
        result = calculator.update(book(2, bid="100", bid_qty=4, ask="103", ask_qty=4))
        self.assertEqual(result.order_flow_imbalance, 0.25)

    def test_order_flow_imbalance_for_best_ask_improvement(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(book(1, bid="99", bid_qty=4, ask="103", ask_qty=4))
        result = calculator.update(book(2, bid="99", bid_qty=4, ask="102", ask_qty=4))
        self.assertEqual(result.order_flow_imbalance, -0.25)

    def test_order_flow_imbalance_keeps_integer_depth_precision(self) -> None:
        calculator = MarketStateCalculator()
        large_quantity = 10**400
        calculator.update(
            book(1, bid="99", bid_qty=large_quantity, ask="103", ask_qty=large_quantity)
        )
        result = calculator.update(
            book(2, bid="100", bid_qty=large_quantity, ask="103", ask_qty=large_quantity)
        )
        self.assertEqual(result.order_flow_imbalance, 0.25)

    def test_fractional_quantities_flow_through_market_state(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(
            book(1, bid="99", bid_qty=Decimal("1.5"), ask="103", ask_qty=Decimal("0.5"))
        )
        result = calculator.update(
            book(2, bid="100", bid_qty=Decimal("1.5"), ask="103", ask_qty=Decimal("0.5"))
        )
        self.assertEqual(result.order_book_imbalance, 0.5)
        self.assertEqual(result.order_flow_imbalance, 0.375)

    def test_momentum_and_volatility_are_updated_from_past_snapshots(self) -> None:
        calculator = MarketStateCalculator(
            MarketStateConfig(momentum_lookback=2, volatility_half_life_ns=10, shock_z_score=1.0)
        )
        first = calculator.update(book(1, bid="99", ask="101"))
        second = calculator.update(book(2, bid="100", ask="102"))
        third = calculator.update(book(3, bid="104", ask="106"))
        self.assertEqual(first.momentum, 0.0)
        self.assertGreater(second.momentum, 0.0)
        self.assertEqual(second.momentum_observations, 1)
        self.assertEqual(second.momentum_window, 2)
        self.assertAlmostEqual(second.ewma_volatility, abs(math.log(101 / 100)))
        self.assertGreater(third.momentum, 0.0)
        self.assertEqual(third.momentum_observations, 2)
        self.assertTrue(third.volatility_shock)

    def test_momentum_uses_configured_snapshot_window(self) -> None:
        calculator = MarketStateCalculator(MarketStateConfig(momentum_lookback=1))
        calculator.update(book(1, bid="99", ask="101"))
        result = calculator.update(book(2, bid="98", ask="100"))
        self.assertEqual(result.momentum, -0.01)

    def test_extreme_positive_price_ratio_keeps_volatility_finite(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(book(1, bid="99", ask="101"))
        result = calculator.update(book(2, bid="1e-1000", ask="3e-1000"))
        self.assertTrue(math.isfinite(result.ewma_volatility))
        expected_log_return = math.log(2.0) - 1002 * math.log(10.0)
        self.assertAlmostEqual(result.ewma_volatility, abs(expected_log_return))

    def test_very_long_timestamp_gap_decays_without_integer_overflow(self) -> None:
        calculator = MarketStateCalculator(MarketStateConfig(volatility_half_life_ns=1))
        calculator.update(book(0))
        result = calculator.update(book(10**400, bid="100", ask="102"))
        self.assertAlmostEqual(result.ewma_volatility, abs(math.log(101 / 100)))

    def test_calculation_failure_does_not_advance_rolling_state(self) -> None:
        calculator = _FailingOnceCalculator()
        reference = MarketStateCalculator()
        first, second = book(1), book(2, bid="100", ask="102", bid_qty=7)
        calculator.update(first)
        reference.update(first)

        calculator.fail_next_volatility_update = True
        with self.assertRaises(ArithmeticError):
            calculator.update(second)

        self.assertEqual(calculator.update(second), reference.update(second))

    def test_rejects_timestamp_or_sequence_rewind_without_mutation(self) -> None:
        calculator = MarketStateCalculator()
        calculator.update(book(2, sequence=20))
        with self.assertRaises(OutOfOrderMarketData):
            calculator.update(book(2, sequence=21))
        with self.assertRaises(OutOfOrderMarketData):
            calculator.update(book(3, sequence=19))
        self.assertEqual(calculator.update(book(4, sequence=22)).timestamp_ns, 4)

    def test_identical_replay_produces_identical_states(self) -> None:
        stream = [book(1), book(2, bid="100", ask="102", bid_qty=7), book(3, bid="99", ask="102")]
        first_calculator = MarketStateCalculator()
        left = [first_calculator.update(snapshot) for snapshot in stream]
        second_calculator = MarketStateCalculator()
        right = [second_calculator.update(snapshot) for snapshot in stream]
        self.assertEqual(left, right)


if __name__ == "__main__":
    unittest.main()
