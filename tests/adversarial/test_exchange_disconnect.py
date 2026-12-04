from decimal import Decimal

from market_maker.execution.models import ExchangeEventType, OrderRecord, OrderState
from market_maker.execution.engine import ExecutionEngine
from market_maker.execution.sim_exchange import SimulatedExchange, SimulatedExchangeConfig
from market_maker.risk import RiskLimits, RiskManager
from market_maker.risk.models import ProposedOrder, Side
from market_maker.market.market_data import BookLevel, BookSnapshot


def test_cancel_takes_effect_while_client_is_disconnected() -> None:
    exchange = SimulatedExchange(
        SimulatedExchangeConfig(
            minimum_ack_latency_ns=0,
            maximum_ack_latency_ns=0,
            minimum_cancel_latency_ns=5,
            maximum_cancel_latency_ns=5,
            rejection_probability=0,
            cancellation_rejection_probability=0,
        )
    )
    order = OrderRecord(
        client_order_id="order-1",
        idempotency_key="key-1",
        symbol="TEST-USD",
        side=Side.BUY,
        price=Decimal("99"),
        quantity=Decimal("1"),
        quote_timestamp_ns=0,
        submitted_at_ns=0,
    )

    assert exchange.submit(order, 0)
    exchange.drain_events(0)
    assert exchange.orders["order-1"].state is OrderState.OPEN
    assert exchange.cancel("order-1", 0)
    exchange.disconnect()

    assert exchange.drain_events(5) == []
    assert exchange.orders["order-1"].state is OrderState.CANCELED
    snapshot = exchange.reconnect(5)
    assert not snapshot.open_orders
    assert [event.kind for event in exchange.drain_events(5)] == [
        ExchangeEventType.CANCEL_ACKNOWLEDGED
    ]


def test_engine_reconnect_advances_venue_and_reconciles_cancel_state() -> None:
    exchange = SimulatedExchange(
        SimulatedExchangeConfig(
            minimum_ack_latency_ns=0,
            maximum_ack_latency_ns=0,
            minimum_cancel_latency_ns=5,
            maximum_cancel_latency_ns=5,
            rejection_probability=0,
            cancellation_rejection_probability=0,
        )
    )
    order = OrderRecord(
        client_order_id="order-2",
        idempotency_key="key-2",
        symbol="TEST-USD",
        side=Side.BUY,
        price=Decimal("99"),
        quantity=Decimal("1"),
        quote_timestamp_ns=0,
        submitted_at_ns=0,
    )
    assert exchange.submit(order, 0)
    exchange.drain_events(0)
    assert exchange.cancel("order-2", 0)
    exchange.disconnect()
    engine = ExecutionEngine(exchange, RiskManager())

    engine.reconnect(5)

    assert engine.connected
    assert engine.orders["order-2"].state is OrderState.CANCELED
    assert not engine.active_orders


def test_pending_new_order_cannot_fill_before_venue_acceptance() -> None:
    exchange = SimulatedExchange(
        SimulatedExchangeConfig(
            minimum_ack_latency_ns=10,
            maximum_ack_latency_ns=10,
            rejection_probability=0,
            fill_probability=1,
            partial_fill_probability=0,
            duplicate_fill_probability=0,
        )
    )
    order = OrderRecord(
        client_order_id="order-3",
        idempotency_key="key-3",
        symbol="TEST-USD",
        side=Side.BUY,
        price=Decimal("99"),
        quantity=Decimal("1"),
        quote_timestamp_ns=0,
        submitted_at_ns=0,
    )
    assert exchange.submit(order, 0)

    exchange.advance_market(
        now_ns=5,
        symbol="TEST-USD",
        mid_price=Decimal("98"),
        aggressor=Side.SELL,
        trade_price=Decimal("98"),
        trade_quantity=Decimal("1"),
    )

    assert exchange.orders["order-3"].state is OrderState.PENDING_NEW
    assert not exchange.fill_history
    assert [event.kind for event in exchange.drain_events(10)] == [
        ExchangeEventType.ACKNOWLEDGED
    ]
    assert exchange.orders["order-3"].state is OrderState.OPEN


def test_stale_market_event_does_not_simulate_a_fill() -> None:
    exchange = SimulatedExchange(
        SimulatedExchangeConfig(
            minimum_ack_latency_ns=0,
            maximum_ack_latency_ns=0,
            minimum_cancel_latency_ns=0,
            maximum_cancel_latency_ns=0,
            rejection_probability=0,
            cancellation_rejection_probability=0,
            fill_probability=1,
            partial_fill_probability=0,
        )
    )
    engine = ExecutionEngine(
        exchange,
        RiskManager(RiskLimits(maximum_market_data_staleness_ns=10)),
    )
    fresh = BookSnapshot(
        timestamp_ns=1,
        sequence=1,
        bids=(BookLevel(Decimal("9.99"), Decimal("2")),),
        asks=(BookLevel(Decimal("10.01"), Decimal("2")),),
    )
    engine.process_market(fresh, now_ns=1)
    submitted = engine.submit(
        ProposedOrder(
            idempotency_key="stale-test",
            symbol="SYNTH-USD",
            side=Side.BUY,
            price=Decimal("10"),
            quantity=Decimal("1"),
            quote_timestamp_ns=1,
        ),
        now_ns=1,
    )
    assert submitted.accepted
    engine.on_timer(1)

    delayed = BookSnapshot(
        timestamp_ns=2,
        sequence=2,
        bids=fresh.bids,
        asks=fresh.asks,
    )
    engine.process_market(
        delayed,
        now_ns=100,
        aggressor=Side.SELL,
        trade_price=Decimal("10"),
        trade_quantity=Decimal("1"),
    )

    assert not exchange.fill_history
    assert engine.risk.kill_switch.active
    engine.on_timer(100)
    assert not engine.active_orders
