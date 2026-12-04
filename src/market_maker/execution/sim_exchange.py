"""Deterministic local exchange adapter for tests and offline evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from collections import deque
from decimal import Decimal
import heapq
import random

from market_maker.execution.models import (
    ExchangeEvent,
    ExchangeEventType,
    FillNotice,
    OrderRecord,
    OrderState,
    ReconciliationSnapshot,
    RemoteOrderSnapshot,
)
from market_maker.execution.portfolio import Portfolio
from market_maker.risk.models import ProposedOrder, Side


@dataclass(frozen=True, slots=True)
class SimulatedExchangeConfig:
    seed: int = 90210
    minimum_ack_latency_ns: int = 100_000
    maximum_ack_latency_ns: int = 8_000_000
    minimum_cancel_latency_ns: int = 100_000
    maximum_cancel_latency_ns: int = 15_000_000
    rejection_probability: float = 0.005
    cancellation_rejection_probability: float = 0.01
    duplicate_fill_probability: float = 0.02
    fill_probability: float = 0.85
    partial_fill_probability: float = 0.65
    maker_fee_fraction: Decimal = Decimal("0.0002")
    fill_lot_size: Decimal = Decimal("0.1")
    maximum_execution_history: int = 100_000
    maximum_order_history: int = 100_000

    def __post_init__(self) -> None:
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        for low, high, label in (
            (self.minimum_ack_latency_ns, self.maximum_ack_latency_ns, "ack latency"),
            (self.minimum_cancel_latency_ns, self.maximum_cancel_latency_ns, "cancel latency"),
        ):
            if low < 0 or high < low:
                raise ValueError(f"invalid {label} range")
        for name in (
            "rejection_probability",
            "cancellation_rejection_probability",
            "duplicate_fill_probability",
            "fill_probability",
            "partial_fill_probability",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 <= value <= 1):
                raise ValueError(f"{name} must be between zero and one")
        if self.maker_fee_fraction < 0 or not self.maker_fee_fraction.is_finite():
            raise ValueError("maker_fee_fraction must be finite and nonnegative")
        if self.fill_lot_size <= 0 or not self.fill_lot_size.is_finite():
            raise ValueError("fill_lot_size must be finite and positive")
        if isinstance(self.maximum_execution_history, bool) or not isinstance(self.maximum_execution_history, int) or self.maximum_execution_history < 1:
            raise ValueError("maximum_execution_history must be a positive integer")
        if isinstance(self.maximum_order_history, bool) or not isinstance(self.maximum_order_history, int) or self.maximum_order_history < 1:
            raise ValueError("maximum_order_history must be a positive integer")


class SimulatedExchange:
    """Small deterministic venue model; it does not claim Yubi compatibility."""

    def __init__(
        self,
        config: SimulatedExchangeConfig | None = None,
        *,
        initial_cash: Decimal = Decimal("100000"),
    ) -> None:
        self.config = config or SimulatedExchangeConfig()
        self.rng = random.Random(self.config.seed)
        self.portfolio = Portfolio(initial_cash)
        self.orders: dict[str, OrderRecord] = {}
        self.execution_ids: set[str] = set()
        self.fill_history: deque[FillNotice] = deque(
            maxlen=self.config.maximum_execution_history
        )
        self.connected = True
        self.current_time_ns = 0
        self._next_sequence = 0
        # Venue state changes happen on the action clock even while the client
        # is disconnected. Reports use a separate queue and are only delivered
        # once connectivity returns.
        self._action_heap: list[tuple[int, int, ExchangeEvent]] = []
        self._delivery_heap: list[tuple[int, int, ExchangeEvent]] = []
        self._trade_counter = 0

    def submit(self, order: OrderRecord, now_ns: int) -> bool:
        if (
            not self.connected
            or order.client_order_id in self.orders
            or len(self.orders) >= self.config.maximum_order_history
        ):
            return False
        remote = OrderRecord(
            client_order_id=order.client_order_id,
            idempotency_key=order.idempotency_key,
            symbol=order.symbol,
            side=order.side,
            price=order.price,
            quantity=order.quantity,
            quote_timestamp_ns=order.quote_timestamp_ns,
            submitted_at_ns=now_ns,
        )
        self.orders[remote.client_order_id] = remote
        if self.rng.random() < self.config.rejection_probability:
            self._schedule_action(
                self._event(remote.client_order_id, ExchangeEventType.REJECTED, now_ns, reason="simulated venue rejection"),
                now_ns,
                self._latency(self.config.minimum_ack_latency_ns, self.config.maximum_ack_latency_ns),
            )
        else:
            self._schedule_action(
                self._event(remote.client_order_id, ExchangeEventType.ACKNOWLEDGED, now_ns),
                now_ns,
                self._latency(self.config.minimum_ack_latency_ns, self.config.maximum_ack_latency_ns),
            )
        return True

    def cancel(self, client_order_id: str, now_ns: int) -> bool:
        if not self.connected:
            return False
        if self.rng.random() < self.config.cancellation_rejection_probability:
            return False
        order = self.orders.get(client_order_id)
        if order is None or not order.is_active:
            return False
        self._schedule_action(
            self._event(client_order_id, ExchangeEventType.CANCEL_ACKNOWLEDGED, now_ns),
            now_ns,
            self._latency(
                self.config.minimum_cancel_latency_ns,
                self.config.maximum_cancel_latency_ns,
            ),
        )
        return True

    def advance_market(
        self,
        *,
        now_ns: int,
        symbol: str,
        mid_price: Decimal,
        aggressor: Side | None,
        trade_price: Decimal,
        trade_quantity: Decimal,
    ) -> None:
        self.advance_time(now_ns)
        self.portfolio.update_mark(symbol, mid_price)
        if aggressor is not None and trade_quantity > 0:
            candidates = sorted(
                (order for order in self.orders.values()
                 if order.state in {OrderState.OPEN, OrderState.PARTIALLY_FILLED}
                 and order.symbol == symbol
                 and order.side is (Side.SELL if aggressor is Side.BUY else Side.BUY)),
                key=lambda order: (
                    -order.price if order.side is Side.BUY else order.price,
                    order.submitted_at_ns,
                    order.client_order_id,
                ),
            )
            remaining_trade = trade_quantity
            for order in candidates:
                if remaining_trade <= 0 or self.rng.random() > self.config.fill_probability:
                    continue
                crossed = (
                    order.price <= trade_price
                    if order.side is Side.SELL
                    else order.price >= trade_price
                )
                if not crossed:
                    continue
                available = min(order.remaining_quantity, remaining_trade)
                if len(self.execution_ids) >= self.config.maximum_execution_history:
                    continue
                if self.rng.random() < self.config.partial_fill_probability:
                    available *= Decimal(self.rng.randint(25, 100)) / Decimal(100)
                fill_quantity = self._round_down(available, self.config.fill_lot_size)
                if fill_quantity <= 0:
                    continue
                self._trade_counter += 1
                execution_id = f"sim-exec-{self.config.seed}-{self._trade_counter}"
                fee = fill_quantity * order.price * self.config.maker_fee_fraction
                self.portfolio.apply_fill(
                    order.symbol, order.side, fill_quantity, order.price, fee
                )
                order.filled_quantity += fill_quantity
                order.average_fill_price = (
                    (order.average_fill_price * (order.filled_quantity - fill_quantity)
                     + order.price * fill_quantity)
                    / order.filled_quantity
                )
                if order.filled_quantity >= order.quantity:
                    order.state = OrderState.FILLED
                elif order.state is not OrderState.PENDING_CANCEL:
                    order.state = OrderState.PARTIALLY_FILLED
                self.execution_ids.add(execution_id)
                self.fill_history.append(
                    FillNotice(
                        execution_id,
                        order.client_order_id,
                        order.symbol,
                        order.side,
                        order.price,
                        fill_quantity,
                        now_ns,
                        mid_price,
                    )
                )
                event = self._event(
                    order.client_order_id,
                    ExchangeEventType.FILL,
                    now_ns,
                    execution_id=execution_id,
                    fill_quantity=fill_quantity,
                    fill_price=order.price,
                    reference_mid=mid_price,
                )
                self._schedule_delivery(event, now_ns, self._latency(
                    self.config.minimum_ack_latency_ns, self.config.maximum_ack_latency_ns
                ))
                if self.rng.random() < self.config.duplicate_fill_probability:
                    duplicate = self._event(
                        order.client_order_id,
                        ExchangeEventType.FILL,
                        now_ns,
                        execution_id=execution_id,
                        fill_quantity=fill_quantity,
                        fill_price=order.price,
                        reference_mid=mid_price,
                    )
                    self._schedule_delivery(duplicate, now_ns, self._latency(
                        self.config.minimum_ack_latency_ns, self.config.maximum_ack_latency_ns
                    ))
                remaining_trade -= fill_quantity

    def drain_events(self, now_ns: int) -> list[ExchangeEvent]:
        self.advance_time(now_ns)
        if not self.connected:
            return []
        ready: list[ExchangeEvent] = []
        while self._delivery_heap and self._delivery_heap[0][0] <= now_ns:
            received_at_ns, _, event = heapq.heappop(self._delivery_heap)
            ready.append(replace(event, received_at_ns=received_at_ns))
        return ready

    def advance_time(self, now_ns: int) -> None:
        """Apply due venue actions regardless of whether reports can be delivered."""
        if now_ns < self.current_time_ns:
            raise ValueError("simulated exchange time cannot move backwards")
        self.current_time_ns = now_ns
        while self._action_heap and self._action_heap[0][0] <= now_ns:
            action_at_ns, _, event = heapq.heappop(self._action_heap)
            order = self.orders.get(event.client_order_id)
            if order is not None:
                if event.kind is ExchangeEventType.ACKNOWLEDGED:
                    if order.state is OrderState.PENDING_NEW:
                        order.state = OrderState.OPEN
                elif event.kind is ExchangeEventType.CANCEL_ACKNOWLEDGED:
                    if order.is_active and order.filled_quantity < order.quantity:
                        order.state = OrderState.CANCELED
                elif event.kind in {ExchangeEventType.REJECTED, ExchangeEventType.EXPIRED}:
                    if order.is_active and order.filled_quantity < order.quantity:
                        order.state = (
                            OrderState.REJECTED
                            if event.kind is ExchangeEventType.REJECTED
                            else OrderState.EXPIRED
                        )
            self._schedule_delivery(event, action_at_ns, 0)

    def disconnect(self) -> None:
        self.connected = False

    def reconnect(self, now_ns: int | None = None) -> ReconciliationSnapshot:
        self.advance_time(self.current_time_ns if now_ns is None else now_ns)
        self.connected = True
        return self.reconciliation_snapshot()

    def reconciliation_snapshot(self) -> ReconciliationSnapshot:
        history = tuple(
            RemoteOrderSnapshot(
                client_order_id=order.client_order_id,
                idempotency_key=order.idempotency_key,
                symbol=order.symbol,
                side=order.side,
                price=order.price,
                quantity=order.quantity,
                filled_quantity=order.filled_quantity,
                average_fill_price=order.average_fill_price,
                quote_timestamp_ns=order.quote_timestamp_ns,
                submitted_at_ns=order.submitted_at_ns,
                state=order.state,
            )
            for order in self.orders.values()
        )
        active = tuple(order for order in history if order.state in {
            OrderState.PENDING_NEW,
            OrderState.OPEN,
            OrderState.PARTIALLY_FILLED,
            OrderState.PENDING_CANCEL,
        })
        return ReconciliationSnapshot(
            timestamp_ns=self.current_time_ns,
            positions=dict(self.portfolio.positions),
            marks=dict(self.portfolio.marks),
            average_cost=dict(self.portfolio.average_cost),
            cash=self.portfolio.cash,
            realized_pnl=self.portfolio.realized_pnl,
            fees_paid=self.portfolio.fees_paid,
            session_start_equity=self.portfolio.session_start_equity,
            peak_equity=self.portfolio.peak_equity,
            open_orders=active,
            order_history=history,
            fills=tuple(self.fill_history),
            execution_ids=frozenset(self.execution_ids),
            exchange_connected=self.connected,
        )

    def _event(
        self,
        client_order_id: str,
        kind: ExchangeEventType,
        now_ns: int,
        *,
        execution_id: str | None = None,
        fill_quantity: Decimal | None = None,
        fill_price: Decimal | None = None,
        reason: str | None = None,
        reference_mid: Decimal | None = None,
    ) -> ExchangeEvent:
        self._next_sequence += 1
        return ExchangeEvent(
            self._next_sequence,
            client_order_id,
            kind,
            now_ns,
            execution_id,
            fill_quantity,
            fill_price,
            reason,
            None,
            reference_mid,
        )

    def _schedule_action(self, event: ExchangeEvent, now_ns: int, latency_ns: int) -> None:
        heapq.heappush(
            self._action_heap, (now_ns + latency_ns, event.sequence, event)
        )

    def _schedule_delivery(self, event: ExchangeEvent, now_ns: int, latency_ns: int) -> None:
        heapq.heappush(
            self._delivery_heap, (now_ns + latency_ns, event.sequence, event)
        )

    def _latency(self, minimum: int, maximum: int) -> int:
        return self.rng.randint(minimum, maximum)

    @staticmethod
    def _round_down(value: Decimal, step: Decimal) -> Decimal:
        quotient = (value / step).to_integral_value(rounding="ROUND_FLOOR")
        return quotient * step

