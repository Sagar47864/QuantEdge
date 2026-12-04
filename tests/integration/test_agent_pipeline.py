from decimal import Decimal

from market_maker.execution.engine import ExecutionEngine
from market_maker.execution.sim_exchange import SimulatedExchange
from market_maker.market.market_data import BookLevel, BookSnapshot
from market_maker.risk import RiskManager
from market_maker.backtesting.evaluator import run_one, strategy_variants
from market_maker.backtesting.scenarios import ScenarioKind


def test_transport_fault_pipeline_is_seed_reproducible() -> None:
    strategy, toxicity = strategy_variants()["complete_toxicity_aware"]
    args = {
        "phase": "integration",
        "seed": 771,
        "kind": ScenarioKind.TRANSPORT_FAULTS,
        "event_count": 30,
        "variant_name": "complete_toxicity_aware",
        "strategy_config": strategy,
        "toxicity_config": toxicity,
    }

    first = run_one(**args)
    replay = run_one(**args)

    assert first == replay
    assert first["events"] == 30
    assert first["scenario"] == ScenarioKind.TRANSPORT_FAULTS.value
    assert first["simulation_assumptions"]["data_source"] == (
        "seeded synthetic top-of-book generator"
    )


def test_engine_marks_the_configured_instrument_symbol() -> None:
    snapshot = BookSnapshot(
        timestamp_ns=1,
        sequence=1,
        bids=(BookLevel(Decimal("9.99"), Decimal("1")),),
        asks=(BookLevel(Decimal("10.01"), Decimal("1")),),
    )
    exchange = SimulatedExchange()
    engine = ExecutionEngine(exchange, RiskManager())

    engine.process_market(snapshot, now_ns=1, symbol="ALT-USD")

    assert engine.portfolio.marks["ALT-USD"] == Decimal("10")
    assert exchange.portfolio.marks["ALT-USD"] == Decimal("10")
