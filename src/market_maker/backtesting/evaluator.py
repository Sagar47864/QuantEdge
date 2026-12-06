"""Seeded same-scenario strategy evaluation with out-of-sample reporting."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import json
import math
from pathlib import Path
import statistics
import sys

from market_maker.analytics import HoldingTimeTracker, ToxicityConfig, ToxicityEstimator
from market_maker.execution import (
    AgentConfig,
    ExecutionEngine,
    MarketMakingAgent,
    SimulatedExchange,
    SimulatedExchangeConfig,
)
from market_maker.market import MarketStateCalculator
from market_maker.execution.models import OrderState
from market_maker.risk import RiskLimits, RiskManager
from market_maker.strategy import (
    AvellanedaStoikovConfig,
    FairValueConfig,
    InventoryPricingConfig,
    OrderSizingConfig,
    QuoteGenerator,
    QuoteStrategyConfig,
    SpreadOptimizerConfig,
)

from .scenarios import ScenarioGenerator, ScenarioKind, ScenarioSpec, scenarios_for_phase

DEVELOPMENT_SEEDS = (101, 202)
OUT_OF_SAMPLE_SEEDS = (2027, 4099)
INITIAL_CASH = Decimal("100000")
INSTRUMENT = "SYNTH-USD"


def strategy_variants() -> dict[str, tuple[QuoteStrategyConfig, ToxicityConfig]]:
    sizing = OrderSizingConfig(
        base_order_size=Decimal("1"), maximum_order_size=Decimal("3")
    )
    avellaneda = AvellanedaStoikovConfig(
        risk_aversion=0.01,
        arrival_sensitivity=1_000_000_000.0,
        trading_horizon_updates=30,
    )
    baseline_spread = SpreadOptimizerConfig(
        base_half_spread_fraction=Decimal("0.0002"),
        minimum_half_spread_fraction=Decimal("0.0002"),
        maximum_half_spread_fraction=Decimal("0.0002"),
        volatility_multiplier=Decimal(0),
        inventory_spread_fraction=Decimal(0),
        volatility_shock_multiplier=Decimal(1),
        smoothing_alpha=Decimal(1),
    )
    baseline_fair = FairValueConfig(
        microprice_weight=0, imbalance_weight=0, momentum_weight=0
    )
    no_toxicity = ToxicityConfig(maximum_fraction=Decimal(0))
    full_toxicity = ToxicityConfig(
        horizon_updates=3,
        ewma_alpha=Decimal("0.3"),
        maximum_fraction=Decimal("0.01"),
    )
    fixed = QuoteStrategyConfig(
        fair_value=baseline_fair,
        avellaneda_stoikov=avellaneda,
        inventory_pricing=InventoryPricingConfig(
            inventory_penalty_fraction=Decimal(0),
            maximum_adjustment_fraction=Decimal("0.02"),
        ),
        spread=baseline_spread,
        sizing=sizing,
    )
    inventory = replace(
        fixed,
        inventory_pricing=InventoryPricingConfig(
            inventory_penalty_fraction=Decimal("0.001"),
            maximum_adjustment_fraction=Decimal("0.02"),
        ),
        spread=replace(
            baseline_spread,
            base_half_spread_fraction=Decimal("0.0002"),
            minimum_half_spread_fraction=Decimal("0.00005"),
            maximum_half_spread_fraction=Decimal("0.02"),
            inventory_spread_fraction=Decimal("0.0002"),
            volatility_multiplier=Decimal("0.5"),
            volatility_shock_multiplier=Decimal("1.5"),
        ),
    )
    microprice = replace(
        fixed,
        fair_value=FairValueConfig(
            microprice_weight=0.75,
            imbalance_weight=0.25,
            momentum_weight=0.25,
        ),
        spread=replace(
            baseline_spread,
            minimum_half_spread_fraction=Decimal("0.00005"),
            maximum_half_spread_fraction=Decimal("0.02"),
            volatility_multiplier=Decimal("0.5"),
            volatility_shock_multiplier=Decimal("1.5"),
        ),
    )
    complete = QuoteStrategyConfig(
        fair_value=FairValueConfig(),
        avellaneda_stoikov=avellaneda,
        inventory_pricing=InventoryPricingConfig(
            inventory_penalty_fraction=Decimal("0.001"),
            maximum_adjustment_fraction=Decimal("0.02"),
            bid_sensitivity=Decimal("1.1"),
            ask_sensitivity=Decimal("0.9"),
        ),
        spread=SpreadOptimizerConfig(
            base_half_spread_fraction=Decimal("0.0001"),
            minimum_half_spread_fraction=Decimal("0.00005"),
            maximum_half_spread_fraction=Decimal("0.03"),
            volatility_multiplier=Decimal("1.2"),
            inventory_spread_fraction=Decimal("0.0002"),
            volatility_shock_multiplier=Decimal("1.8"),
            toxicity_multiplier=Decimal(1),
            smoothing_alpha=Decimal("0.5"),
        ),
        sizing=sizing,
    )
    no_imbalance = replace(
        complete,
        fair_value=replace(complete.fair_value, imbalance_weight=0),
    )
    no_volatility = replace(
        complete,
        fair_value=replace(complete.fair_value, imbalance_weight=0),
        avellaneda_stoikov=replace(complete.avellaneda_stoikov, volatility_scale=0),
        spread=replace(
            complete.spread,
            volatility_multiplier=Decimal(0),
            volatility_shock_multiplier=Decimal(1),
        ),
    )
    no_inventory = replace(
        complete,
        inventory_pricing=replace(
            complete.inventory_pricing,
            inventory_penalty_fraction=Decimal(0),
        ),
        spread=replace(complete.spread, inventory_spread_fraction=Decimal(0)),
    )
    return {
        "fixed_spread_baseline": (fixed, no_toxicity),
        "inventory_aware": (inventory, no_toxicity),
        "microprice_imbalance": (microprice, no_toxicity),
        "complete_toxicity_aware": (complete, full_toxicity),
        "ablation_no_toxicity": (complete, no_toxicity),
        "ablation_no_imbalance": (no_imbalance, full_toxicity),
        "ablation_no_volatility": (no_volatility, full_toxicity),
        "ablation_no_inventory": (no_inventory, full_toxicity),
    }


def run_one(
    *,
    phase: str,
    seed: int,
    kind: ScenarioKind,
    event_count: int,
    variant_name: str,
    strategy_config: QuoteStrategyConfig,
    toxicity_config: ToxicityConfig,
    include_timeseries: bool = False,
) -> dict[str, object]:
    events = ScenarioGenerator(
        ScenarioSpec(kind=kind, seed=seed, event_count=event_count)
    ).generate()
    transport_stress = kind is ScenarioKind.TRANSPORT_FAULTS
    toxic_stress = kind in {ScenarioKind.TOXIC_FLOW, ScenarioKind.INVENTORY_ACCUMULATION}
    exchange_config = SimulatedExchangeConfig(
        seed=seed + 77,
        minimum_ack_latency_ns=100_000,
        maximum_ack_latency_ns=8_000_000,
        minimum_cancel_latency_ns=100_000,
        maximum_cancel_latency_ns=15_000_000,
        rejection_probability=0.02 if transport_stress else 0.005,
        cancellation_rejection_probability=0.15 if transport_stress else 0.01,
        duplicate_fill_probability=0.15 if toxic_stress else 0.02,
        fill_probability=0.9,
        partial_fill_probability=0.7,
        maker_fee_fraction=Decimal("0.0002"),
    )
    exchange = SimulatedExchange(exchange_config, initial_cash=INITIAL_CASH)
    risk = RiskManager(
        RiskLimits(
            maximum_absolute_inventory=Decimal("10"),
            maximum_order_quantity=Decimal("3"),
            maximum_order_notional=Decimal("500"),
            maximum_gross_exposure=Decimal("5000"),
            maximum_daily_loss=Decimal("1000"),
            maximum_drawdown_fraction=Decimal("0.05"),
            maximum_outstanding_orders=20,
            maximum_quote_age_ns=2_000_000_000,
            maximum_market_data_staleness_ns=1_000_000_000,
            maximum_submissions_per_window=100,
            maximum_cancellations_per_window=100,
            rate_window_ns=1_000_000_000,
            maximum_inventory_concentration=Decimal("1"),
        )
    )
    execution = ExecutionEngine(exchange, risk, initial_cash=INITIAL_CASH)
    agent = MarketMakingAgent(
        market_state_calculator=MarketStateCalculator(),
        quote_generator=QuoteGenerator(strategy_config),
        execution=execution,
        toxicity=ToxicityEstimator(toxicity_config),
        config=AgentConfig(maker_fee_fraction=exchange_config.maker_fee_fraction),
    )

    intent_count = 0
    intent_quantity = Decimal(0)
    quote_events = 0
    inventory_path: list[float] = []
    equity_path: list[float] = [float(INITIAL_CASH)]
    equity_decimal_path: list[Decimal] = [INITIAL_CASH]
    spread_capture = Decimal(0)
    all_fills = []
    trace_rows: list[dict[str, object]] = []
    trace_executions: list[dict[str, object]] = []
    trace_markouts: list[dict[str, object]] = []
    seen_execution_ids: set[str] = set()
    seen_markout_ids: set[str] = set()
    trace_spread_capture = Decimal(0)
    trace_peak_equity = INITIAL_CASH
    start_timestamp_ns = events[0].snapshot.timestamp_ns
    running_adverse_total = Decimal(0)

    def record_new_trace_fills() -> None:
        nonlocal trace_spread_capture
        for fill in exchange.fill_history:
            if fill.execution_id in seen_execution_ids:
                continue
            seen_execution_ids.add(fill.execution_id)
            capture = fill.side.sign * (fill.reference_mid - fill.price) * fill.quantity
            trace_spread_capture += capture
            trace_executions.append(
                {
                    "execution_id": fill.execution_id,
                    "timestamp_ns": fill.timestamp_ns,
                    "elapsed_ms": (fill.timestamp_ns - start_timestamp_ns) / 1_000_000,
                    "side": fill.side.value,
                    "price": str(fill.price),
                    "quantity": str(fill.quantity),
                    "reference_mid": str(fill.reference_mid),
                    "spread_capture": str(capture),
                }
            )

    for event in events:
        step = agent.on_market_event(event)
        # Pending submissions reserve risk capacity but cannot yet execute.
        resting_orders = [
            order for order in exchange.orders.values()
            if order.state in {OrderState.OPEN, OrderState.PARTIALLY_FILLED}
            and order.remaining_quantity > 0
        ]
        if resting_orders:
            quote_events += 1
        for result in step.submissions:
            intent_count += 1
            intent_quantity += result.proposed_quantity
        all_fills.extend(step.fills)
        for fill in step.fills:
            spread_capture += (
                fill.side.sign * (fill.reference_mid - fill.price) * fill.quantity
            )
        if include_timeseries:
            record_new_trace_fills()
            markout_values: list[Decimal] = []
            for observation in agent.toxicity.observations:
                if observation.execution_id in seen_markout_ids:
                    continue
                seen_markout_ids.add(observation.execution_id)
                running_adverse_total += observation.adverse_fraction
                markout_values.append(observation.adverse_fraction)
                trace_markouts.append(
                    {
                        "execution_id": observation.execution_id,
                        "timestamp_ns": step.timestamp_ns,
                        "elapsed_ms": (step.timestamp_ns - start_timestamp_ns) / 1_000_000,
                        "side": observation.side.value,
                        "signed_markout_fraction": str(observation.signed_markout_fraction),
                        "adverse_fraction": str(observation.adverse_fraction),
                    }
                )

            state = step.market_state
            decision = step.decision
            active_bids = [order.price for order in resting_orders if order.side.value == "buy"]
            active_asks = [order.price for order in resting_orders if order.side.value == "sell"]
            equity = exchange.portfolio.equity
            trace_peak_equity = max(trace_peak_equity, equity)
            drawdown = (
                (trace_peak_equity - equity) / trace_peak_equity
                if trace_peak_equity > 0
                else Decimal(0)
            )
            trace_rows.append(
                {
                    "event_index": len(trace_rows),
                    "timestamp_ns": step.timestamp_ns,
                    "elapsed_ms": (step.timestamp_ns - start_timestamp_ns) / 1_000_000,
                    "mid_price": str(state.mid_price) if state is not None else None,
                    "microprice": str(state.microprice) if state is not None else None,
                    "order_book_imbalance": state.order_book_imbalance if state is not None else None,
                    "order_flow_imbalance": state.order_flow_imbalance if state is not None else None,
                    "fair_value": str(decision.fair_value) if decision is not None and decision.fair_value is not None else None,
                    "reservation_price": str(decision.reservation_price) if decision is not None and decision.reservation_price is not None else None,
                    "target_bid_price": str(decision.bid_price) if decision is not None and decision.bid_price is not None else None,
                    "target_ask_price": str(decision.ask_price) if decision is not None and decision.ask_price is not None else None,
                    "active_bid_price": str(max(active_bids)) if active_bids else None,
                    "active_ask_price": str(min(active_asks)) if active_asks else None,
                    "inventory": str(exchange.portfolio.positions.get(INSTRUMENT, Decimal(0))),
                    "cash": str(exchange.portfolio.cash),
                    "equity": str(equity),
                    "net_pnl": str(equity - INITIAL_CASH),
                    "drawdown_fraction": str(drawdown),
                    "cumulative_spread_capture": str(trace_spread_capture),
                    "average_adverse_markout_fraction": (
                        str(running_adverse_total / len(trace_markouts))
                        if trace_markouts else None
                    ),
                    "toxicity_adjustment_fraction": str(step.toxicity_fraction),
                    "new_markout_count": len(markout_values),
                }
            )
        inventory_path.append(float(exchange.portfolio.positions.get(INSTRUMENT, Decimal(0))))
        equity_path.append(float(exchange.portfolio.equity))
        equity_decimal_path.append(exchange.portfolio.equity)

    if not execution.connected:
        agent.reconnect()
    end_time = events[-1].snapshot.timestamp_ns + 20_000_000
    execution.activate_kill_switch("backtest complete", end_time)
    execution.on_timer(end_time + 20_000_000)
    # A final authoritative snapshot captures any event reports delayed past the last quote.
    agent.reconnect()
    final_fills = execution.take_new_fills()
    all_fills.extend(final_fills)
    for fill in final_fills:
        spread_capture += (
            fill.side.sign * (fill.reference_mid - fill.price) * fill.quantity
        )

    actual_portfolio = exchange.portfolio
    if include_timeseries:
        record_new_trace_fills()
        last_row = trace_rows[-1] if trace_rows else {}
        final_equity = actual_portfolio.equity
        trace_peak_equity = max(trace_peak_equity, final_equity)
        final_drawdown = (
            (trace_peak_equity - final_equity) / trace_peak_equity
            if trace_peak_equity > 0
            else Decimal(0)
        )
        trace_rows.append(
            {
                "event_index": event_count,
                "timestamp_ns": end_time + 20_000_000,
                "elapsed_ms": (end_time + 20_000_000 - start_timestamp_ns) / 1_000_000,
                "mid_price": last_row.get("mid_price"),
                "microprice": last_row.get("microprice"),
                "order_book_imbalance": last_row.get("order_book_imbalance"),
                "order_flow_imbalance": last_row.get("order_flow_imbalance"),
                "fair_value": last_row.get("fair_value"),
                "reservation_price": last_row.get("reservation_price"),
                "target_bid_price": None,
                "target_ask_price": None,
                "active_bid_price": None,
                "active_ask_price": None,
                "inventory": str(actual_portfolio.positions.get(INSTRUMENT, Decimal(0))),
                "cash": str(actual_portfolio.cash),
                "equity": str(final_equity),
                "net_pnl": str(final_equity - INITIAL_CASH),
                "drawdown_fraction": str(final_drawdown),
                "cumulative_spread_capture": str(trace_spread_capture),
                "average_adverse_markout_fraction": (
                    str(running_adverse_total / len(trace_markouts))
                    if trace_markouts else None
                ),
                "toxicity_adjustment_fraction": None,
                "new_markout_count": 0,
                "terminal_settlement": True,
            }
        )
    inventory_path.append(
        float(actual_portfolio.positions.get(INSTRUMENT, Decimal(0)))
    )
    equity_path.append(float(actual_portfolio.equity))
    equity_decimal_path.append(actual_portfolio.equity)
    net_pnl = actual_portfolio.equity - INITIAL_CASH
    gross_pnl = net_pnl + actual_portfolio.fees_paid
    returns = [
        (equity_path[index] - equity_path[index - 1]) / equity_path[index - 1]
        for index in range(1, len(equity_path))
        if equity_path[index - 1] != 0
    ]
    return_std = statistics.stdev(returns) if len(returns) > 1 else 0.0
    event_sharpe = (
        statistics.mean(returns) / return_std * math.sqrt(len(returns))
        if return_std > 0
        else 0.0
    )
    peak = equity_path[0]
    max_drawdown = 0.0
    for equity in equity_path:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
    tracker = HoldingTimeTracker()
    tracker.add_fills(all_fills)
    fills_quantity = sum((fill.quantity for fill in all_fills), Decimal(0))
    submitted_qty = max(intent_quantity, Decimal(0))
    average_inventory = (
        statistics.mean(abs(value) for value in inventory_path)
        if inventory_path else 0.0
    )
    inventory_stdev = statistics.pstdev(inventory_path) if len(inventory_path) > 1 else 0.0
    toxicity_observations = agent.toxicity.observations
    adverse_markouts = [float(item.adverse_fraction) for item in toxicity_observations]
    ack_latencies = list(execution.ack_latencies_ns)
    fill_latencies = list(execution.fill_latencies_ns)
    counters = execution.counters
    attempt_count = max(intent_count, 1)
    report: dict[str, object] = {
        "phase": phase,
        "seed": seed,
        "scenario": kind.value,
        "variant": variant_name,
        "events": event_count,
        "gross_pnl": str(gross_pnl),
        "net_pnl_after_fees": str(net_pnl),
        "fees_paid": str(actual_portfolio.fees_paid),
        "event_sharpe": round(event_sharpe, 6),
        "sharpe_assumption": "unannualized equity returns with terminal settlement; sample standard deviation; sqrt(return_count) scaling",
        "maximum_drawdown_fraction": round(max_drawdown, 8),
        "maximum_daily_loss": str(
            max(Decimal(0), INITIAL_CASH - min(equity_decimal_path))
        ),
        "fill_rate_by_quantity": round(float(fills_quantity / submitted_qty), 8) if submitted_qty else 0.0,
        "order_rejection_rate": round(
            (counters.risk_rejections + counters.venue_rejections) / attempt_count,
            8,
        ),
        "pretrade_rejection_rate": round(
            counters.risk_rejections / attempt_count, 8
        ),
        "risk_rejections": counters.risk_rejections,
        "venue_rejections": counters.venue_rejections,
        "spread_capture_per_fill_quantity": str(spread_capture / fills_quantity) if fills_quantity else "0",
        "inventory_utilization_fraction": round(average_inventory / float(risk.limits.maximum_absolute_inventory), 8),
        "inventory_volatility": round(inventory_stdev, 8),
        "average_holding_time_seconds": (
            round(float(tracker.average_holding_time_ns / Decimal(1_000_000_000)), 8)
            if tracker.average_holding_time_ns is not None else None
        ),
        "average_adverse_markout_fraction": round(statistics.mean(adverse_markouts), 8) if adverse_markouts else None,
        "matured_markout_count": len(adverse_markouts),
        "quote_uptime_fraction": round(quote_events / event_count, 8),
        "cancellation_rate": round(counters.cancellation_requests / attempt_count, 8),
        "cancellation_rejections": counters.cancellation_rejections,
        "duplicate_fill_reports": counters.duplicate_fills,
        "out_of_order_events": counters.out_of_order_events,
        "unknown_order_events": counters.unknown_order_events,
        "average_ack_latency_ms": _mean_ms(ack_latencies),
        "p50_ack_latency_ms": _percentile_ms(ack_latencies, 0.50),
        "p95_ack_latency_ms": _percentile_ms(ack_latencies, 0.95),
        "p99_ack_latency_ms": _percentile_ms(ack_latencies, 0.99),
        "average_fill_report_latency_ms": _mean_ms(fill_latencies),
        "p95_fill_report_latency_ms": _percentile_ms(fill_latencies, 0.95),
        "p99_fill_report_latency_ms": _percentile_ms(fill_latencies, 0.99),
        "open_orders_at_end": len(execution.active_orders),
        "quote_attempts": intent_count,
        "fills": counters.fills,
        "simulation_assumptions": {
            "maker_fee_fraction": str(exchange_config.maker_fee_fraction),
            "network_ack_latency_ns": [exchange_config.minimum_ack_latency_ns, exchange_config.maximum_ack_latency_ns],
            "partial_fills": True,
            "queue_position_model": "none; marketable simulated aggressor flow can fill displayed passive orders",
            "quote_uptime_definition": "fraction of market events with at least one executable resting venue order after processing",
            "data_source": "seeded synthetic top-of-book generator",
        },
    }
    if include_timeseries:
        report["trace_schema_version"] = 2
        report["trace"] = {
            "kind": "synthetic_simulation",
            "source": "SimulatedExchange portfolio, fills and live orders, MarketState, and TradingDecision",
            "instrument": INSTRUMENT,
            "initial_cash": str(INITIAL_CASH),
            "time_unit": "milliseconds elapsed from first market event",
            "pnl_definition": "portfolio equity minus initial cash; includes simulated fees",
        }
        report["timeseries"] = trace_rows
        report["executions"] = trace_executions
        report["markouts"] = trace_markouts
    return report


def run_evaluation(event_count: int = 150) -> dict[str, object]:
    if isinstance(event_count, bool) or not isinstance(event_count, int) or event_count < 10:
        raise ValueError("event_count must be an integer of at least 10")
    variants = strategy_variants()
    runs: list[dict[str, object]] = []
    phase_setup = (
        ("development", DEVELOPMENT_SEEDS, scenarios_for_phase("development")),
        ("out_of_sample", OUT_OF_SAMPLE_SEEDS, scenarios_for_phase("out_of_sample")),
    )
    for phase, seeds, scenario_kinds in phase_setup:
        for kind in scenario_kinds:
            for seed in seeds:
                for name, (strategy, toxicity) in variants.items():
                    runs.append(
                        run_one(
                            phase=phase,
                            seed=seed,
                            kind=kind,
                            event_count=event_count,
                            variant_name=name,
                            strategy_config=strategy,
                            toxicity_config=toxicity,
                        )
                    )
    summaries: dict[str, dict[str, object]] = {}
    for phase, _, _ in phase_setup:
        for name in variants:
            selected = [run for run in runs if run["phase"] == phase and run["variant"] == name]
            summaries[f"{phase}:{name}"] = _summarize(selected)
    return {
        "schema_version": 2,
        "environment_python": sys.version.split()[0],
        "event_count_per_run": event_count,
        "development_seeds": list(DEVELOPMENT_SEEDS),
        "out_of_sample_seeds": list(OUT_OF_SAMPLE_SEEDS),
        "development_scenarios": [item.value for item in scenarios_for_phase("development")],
        "out_of_sample_scenarios": [item.value for item in scenarios_for_phase("out_of_sample")],
        "parameter_policy": "fixed development defaults; no tuning performed against out-of-sample scenarios",
        "run_count": len(runs),
        "summary": summaries,
        "runs": runs,
    }


def write_evaluation(path: Path, event_count: int = 150) -> dict[str, object]:
    report = run_evaluation(event_count)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def _summarize(runs: list[dict[str, object]]) -> dict[str, object]:
    keys = (
        "gross_pnl",
        "net_pnl_after_fees",
        "event_sharpe",
        "maximum_drawdown_fraction",
        "fill_rate_by_quantity",
        "order_rejection_rate",
        "pretrade_rejection_rate",
        "spread_capture_per_fill_quantity",
        "inventory_utilization_fraction",
        "inventory_volatility",
        "average_holding_time_seconds",
        "average_adverse_markout_fraction",
        "quote_uptime_fraction",
        "cancellation_rate",
        "p95_ack_latency_ms",
        "p99_ack_latency_ms",
    )
    summary: dict[str, object] = {"runs": len(runs)}
    for key in keys:
        values = [float(run[key]) for run in runs if run.get(key) is not None]
        summary[key] = {
            "mean": round(statistics.mean(values), 8) if values else None,
            "minimum": round(min(values), 8) if values else None,
            "maximum": round(max(values), 8) if values else None,
        }
    return summary


def _percentile_ms(samples: list[int], percentile: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, math.ceil(percentile * len(ordered)) - 1))
    return round(ordered[index] / 1_000_000, 8)


def _mean_ms(samples: list[int]) -> float | None:
    return round(statistics.mean(samples) / 1_000_000, 8) if samples else None
