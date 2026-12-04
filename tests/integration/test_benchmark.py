from __future__ import annotations

import unittest

from market_maker.backtesting.strategy_benchmark import run_benchmark


class StrategyBenchmarkTests(unittest.TestCase):
    def test_seeded_benchmark_executes_and_replays_consistently(self) -> None:
        report = run_benchmark(seed=418, event_count=60)
        self.assertEqual(report["dataset"], "synthetic seeded top-of-book snapshots; no fills or PnL model")
        variants = report["variants"]
        self.assertEqual(
            set(variants),
            {
                "fixed_relative_spread_mid_baseline",
                "inventory_aware",
                "microprice_enhanced",
                "combined_quantitative",
            },
        )
        for metrics in variants.values():
            self.assertEqual(metrics["decisions"], 60)
            self.assertEqual(metrics["invalid_quote_count"], 0)
            self.assertTrue(metrics["replay_consistent"])


if __name__ == "__main__":
    unittest.main()
