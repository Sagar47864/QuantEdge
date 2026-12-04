"""Deterministic signal/quote benchmark on explicitly synthetic books.

This measures quote construction only. It does not simulate fills or estimate
PnL, Sharpe, or execution performance.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal
import json
import math
from pathlib import Path
import random
import sys
from time import perf_counter_ns

from market_maker.market import BookLevel, BookSnapshot, MarketState, MarketStateCalculator
from market_maker.strategy import (
    AvellanedaStoikovConfig,
    ExposureState,
    FairValueConfig,
    InstrumentRules,
    InventoryPricingConfig,
    OrderSizingConfig,
    QuoteGenerator,
    QuoteRequest,
    QuoteStrategyConfig,
    SpreadOptimizerConfig,
    TradingDecision,
)


@dataclass(frozen=True, slots=True)
class SyntheticObservation:
    snapshot: BookSnapshot
    market_state: MarketState
    inventory: Decimal


def create_observations(seed: int, count: int) -> list[SyntheticObservation]:
    rng = random.Random(seed)
    calculator = MarketStateCalculator()
    mid_ticks = 10_000
    observations: list[SyntheticObservation] = []
    for event_index in range(count):
        mid_ticks += rng.choice((-2, -1, 0, 0, 1, 2))
        spread_ticks = rng.randint(2, 8)
        bid_ticks = mid_ticks - spread_ticks // 2
        ask_ticks = bid_ticks + spread_ticks
        snapshot = BookSnapshot(
            timestamp_ns=event_index + 1,
            sequence=event_index,
            bids=(
                BookLevel(Decimal(bid_ticks).scaleb(-2), rng.randint(1, 20)),
            ),
            asks=(
                BookLevel(Decimal(ask_ticks).scaleb(-2), rng.randint(1, 20)),
            ),
        )
        state = calculator.update(snapshot)
        inventory = Decimal((event_index % 41) - 20) / Decimal(4)
        observations.append(SyntheticObservation(snapshot, state, inventory))
    return observations


def strategy_variants() -> dict[str, QuoteStrategyConfig]:
    shared_as = AvellanedaStoikovConfig(
        risk_aversion=0.01,
        arrival_sensitivity=1_000_000_000.0,
        trading_horizon_updates=20,
    )
    shared_sizing = OrderSizingConfig(
        base_order_size=Decimal("1"), maximum_order_size=Decimal("3")
    )
    return {
        "fixed_relative_spread_mid_baseline": QuoteStrategyConfig(
            fair_value=FairValueConfig(
                microprice_weight=0,
                imbalance_weight=0,
                momentum_weight=0,
            ),
            avellaneda_stoikov=shared_as,
            inventory_pricing=InventoryPricingConfig(
                inventory_penalty_fraction=Decimal(0),
                maximum_adjustment_fraction=Decimal("0.02"),
            ),
            spread=SpreadOptimizerConfig(
                base_half_spread_fraction=Decimal("0.0002"),
                minimum_half_spread_fraction=Decimal("0.0002"),
                maximum_half_spread_fraction=Decimal("0.0002"),
                volatility_multiplier=Decimal(0),
                inventory_spread_fraction=Decimal(0),
                volatility_shock_multiplier=Decimal(1),
                smoothing_alpha=Decimal(1),
            ),
            sizing=shared_sizing,
        ),
        "inventory_aware": QuoteStrategyConfig(
            fair_value=FairValueConfig(
                microprice_weight=0,
                imbalance_weight=0,
                momentum_weight=0,
            ),
            avellaneda_stoikov=shared_as,
            inventory_pricing=InventoryPricingConfig(
                inventory_penalty_fraction=Decimal("0.001"),
                maximum_adjustment_fraction=Decimal("0.02"),
            ),
            spread=SpreadOptimizerConfig(
                volatility_multiplier=Decimal(0),
                inventory_spread_fraction=Decimal("0.0002"),
                smoothing_alpha=Decimal("0.5"),
            ),
            sizing=shared_sizing,
        ),
        "microprice_enhanced": QuoteStrategyConfig(
            fair_value=FairValueConfig(
                microprice_weight=0.75,
                imbalance_weight=0.25,
                momentum_weight=0,
            ),
            avellaneda_stoikov=shared_as,
            inventory_pricing=InventoryPricingConfig(
                inventory_penalty_fraction=Decimal(0),
                maximum_adjustment_fraction=Decimal("0.02"),
            ),
            spread=SpreadOptimizerConfig(
                inventory_spread_fraction=Decimal(0),
                smoothing_alpha=Decimal("0.5"),
            ),
            sizing=shared_sizing,
        ),
        "combined_quantitative": QuoteStrategyConfig(
            avellaneda_stoikov=shared_as,
            inventory_pricing=InventoryPricingConfig(
                inventory_penalty_fraction=Decimal("0.001"),
                maximum_adjustment_fraction=Decimal("0.02"),
                bid_sensitivity=Decimal("1.1"),
                ask_sensitivity=Decimal("0.9"),
            ),
            spread=SpreadOptimizerConfig(
                volatility_multiplier=Decimal("1.5"),
                inventory_spread_fraction=Decimal("0.0002"),
                volatility_shock_multiplier=Decimal("1.5"),
                smoothing_alpha=Decimal("0.5"),
            ),
            sizing=shared_sizing,
        ),
    }


def _valid_quote(decision: TradingDecision, rules: InstrumentRules) -> bool:
    if not decision.is_quoting:
        return False
    if decision.bid_price is not None:
        if decision.bid_price <= 0 or decision.bid_price % rules.tick_size != 0:
            return False
        if decision.bid_quantity <= 0 or decision.bid_quantity % rules.lot_size != 0:
            return False
    if decision.ask_price is not None:
        if decision.ask_price <= 0 or decision.ask_price % rules.tick_size != 0:
            return False
        if decision.ask_quantity <= 0 or decision.ask_quantity % rules.lot_size != 0:
            return False
    if decision.bid_price is not None and decision.ask_price is not None:
        if decision.bid_price >= decision.ask_price:
            return False
    return True


def _percentile(samples: list[int], percentile: float) -> int:
    ordered = sorted(samples)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return ordered[index]


def run_variant(
    config: QuoteStrategyConfig,
    observations: list[SyntheticObservation],
    *,
    measure_latency: bool,
) -> tuple[dict[str, object], list[TradingDecision]]:
    engine = QuoteGenerator(config)
    rules = InstrumentRules(Decimal("0.01"), Decimal("0.1"))
    previous_spread: Decimal | None = None
    decisions: list[TradingDecision] = []
    latencies_ns: list[int] = []
    full_spreads: list[Decimal] = []
    inventory_adjustments: list[Decimal] = []
    invalid_count = 0

    for observation in observations:
        request = QuoteRequest(
            snapshot=observation.snapshot,
            market_state=observation.market_state,
            exposure=ExposureState(
                inventory=observation.inventory,
                working_bid_quantity=Decimal(0),
                working_ask_quantity=Decimal(0),
            ),
            instrument_rules=rules,
            previous_half_spread=previous_spread,
        )
        start = perf_counter_ns() if measure_latency else 0
        decision = engine.generate(request)
        if measure_latency:
            latencies_ns.append(perf_counter_ns() - start)
        decisions.append(decision)
        if not _valid_quote(decision, rules):
            if decision.is_quoting:
                invalid_count += 1
        if decision.applied_half_spread is not None:
            previous_spread = decision.applied_half_spread
        if decision.bid_price is not None and decision.ask_price is not None:
            full_spreads.append(decision.ask_price - decision.bid_price)
        if decision.reservation_price is not None and decision.fair_value is not None:
            inventory_adjustments.append(decision.reservation_price - decision.fair_value)

    metrics: dict[str, object] = {
        "decisions": len(decisions),
        "valid_quote_decisions": sum(1 for item in decisions if item.is_quoting and _valid_quote(item, rules)),
        "non_quoting_decisions": sum(1 for item in decisions if not item.is_quoting),
        "invalid_quote_count": invalid_count,
        "two_sided_quote_decisions": len(full_spreads),
        "full_spread_min": str(min(full_spreads)) if full_spreads else None,
        "full_spread_mean": str(sum(full_spreads) / len(full_spreads)) if full_spreads else None,
        "full_spread_max": str(max(full_spreads)) if full_spreads else None,
        "mean_reservation_minus_fair": (
            str(sum(inventory_adjustments) / len(inventory_adjustments))
            if inventory_adjustments
            else None
        ),
        "replay_consistent": None,
    }
    if latencies_ns:
        metrics["decision_latency_us_p50"] = round(_percentile(latencies_ns, 0.50) / 1000, 3)
        metrics["decision_latency_us_p95"] = round(_percentile(latencies_ns, 0.95) / 1000, 3)
    return metrics, decisions


def run_benchmark(seed: int = 20261204, event_count: int = 400) -> dict[str, object]:
    if event_count < 1:
        raise ValueError("event_count must be positive")
    observations = create_observations(seed, event_count)
    results: dict[str, object] = {
        "dataset": "synthetic seeded top-of-book snapshots; no fills or PnL model",
        "seed": seed,
        "events": event_count,
        "environment_python": sys.version.split()[0],
        "variants": {},
    }
    variant_results: dict[str, object] = {}
    for name, config in strategy_variants().items():
        metrics, decisions = run_variant(config, observations, measure_latency=True)
        replay_metrics, replay_decisions = run_variant(
            config, observations, measure_latency=False
        )
        metrics["replay_consistent"] = decisions == replay_decisions
        variant_results[name] = metrics
    results["variants"] = variant_results
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--events", type=int, default=400)
    args = parser.parse_args()
    print(json.dumps(run_benchmark(seed=args.seed, event_count=args.events), indent=2))


if __name__ == "__main__":
    main()
