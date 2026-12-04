from __future__ import annotations

from decimal import Decimal
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quant_edge.market_data import BookLevel, BookSnapshot, MarketDataError  # noqa: E402
from quant_edge.market_state import (  # noqa: E402
    MarketStateCalculator,
    MarketStateConfig,
    OutOfOrderMarketData,
)


def book(
    timestamp: int,
    bid: str = "99",
    bid_qty: int = 5,
    ask: str = "101",
    ask_qty: int = 5,
    sequence: int | None = None,
) -> BookSnapshot:
    return BookSnapshot(
        timestamp_ns=timestamp,
        bids=(BookLevel(Decimal(bid), bid_qty),),
        asks=(BookLevel(Decimal(ask), ask_qty),),
        sequence=sequence,
    )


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


class MarketStateTests(unittest.TestCase):
    def test_config_rejects_invalid_horizons_and_thresholds(self) -> None:
        with self.assertRaises(ValueError):
            MarketStateConfig(momentum_lookback=0)
        with self.assertRaises(ValueError):
            MarketStateConfig(shock_z_score=float("nan"))
        with self.assertRaises(ValueError):
            MarketStateConfig(shock_z_score=True)

    def test_mid_microprice_and_book_imbalance(self) -> None:
        result = MarketStateCalculator().update(book(1, bid_qty=3, ask_qty=1))
        self.assertEqual(result.mid_price, Decimal("100"))
        self.assertEqual(result.microprice, Decimal("100.5"))
        self.assertEqual(result.order_book_imbalance, 0.5)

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

    def test_momentum_and_volatility_are_updated_from_past_snapshots(self) -> None:
        calculator = MarketStateCalculator(
            MarketStateConfig(momentum_lookback=2, volatility_half_life_ns=10, shock_z_score=1.0)
        )
        first = calculator.update(book(1, bid="99", ask="101"))
        second = calculator.update(book(2, bid="100", ask="102"))
        third = calculator.update(book(3, bid="104", ask="106"))
        self.assertEqual(first.momentum, 0.0)
        self.assertGreater(second.momentum, 0.0)
        self.assertAlmostEqual(second.ewma_volatility, abs(math.log(101 / 100)))
        self.assertGreater(third.momentum, 0.0)
        self.assertTrue(third.volatility_shock)

    def test_momentum_uses_configured_snapshot_window(self) -> None:
        calculator = MarketStateCalculator(MarketStateConfig(momentum_lookback=1))
        calculator.update(book(1, bid="99", ask="101"))
        result = calculator.update(book(2, bid="98", ask="100"))
        self.assertEqual(result.momentum, -0.01)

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
