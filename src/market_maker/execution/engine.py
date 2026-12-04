"""Risk-gated order lifecycle and idempotent fill/accounting engine."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import logging

from market_maker.execution.models import (
    CancellationResult,
    ExchangeEvent,
    ExchangeEventType,
    FillNotice,
    OrderRecord,
    OrderState,
    ReconciliationResult,
    ReconciliationSnapshot,
    SubmissionResult,
)
from market_maker.execution.portfolio import Portfolio
from market_maker.execution.sim_exchange import SimulatedExchange
from market_maker.market.market_data import BookSnapshot
from market_maker.risk.engine import RiskManager
from market_maker.risk.models import (
    OrderExposure,
    ProposedOrder,
    RiskDecision,
    RiskRejectionReason,
    RiskSnapshot,
    Side,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionCounters:
    accepted_submissions: int
    risk_rejections: int
    venue_rejections: int
    cancellation_requests: int
    cancellation_rejections: int
    fills: int
    duplicate_fills: int
    unknown_order_events: int
    out_of_order_events: int
    invalid_fills: int
    reconciliation_runs: int


class ExecutionEngine:
    """The only route from a quote intent to the simulated venue."""

    def __init__(
        self,
        adapter: SimulatedExchange,
        risk: RiskManager,
        *,
        initial_cash: Decimal = Decimal("100000"),
    ) -> None:
        self.adapter = adapter
        self.risk = risk
        self.portfolio = Portfolio(initial_cash)
        self.orders: dict[str, OrderRecord] = {}
        self._idempotency: dict[str, tuple[tuple[object, ...], SubmissionResult]] = {}
        self._seen_execution_ids: set[str] = set()
        self._connected = adapter.connected
        self._last_market_timestamp_ns: int | None = None
        self._last_now_ns: int | None = None
        self._last_reconciliation_timestamp_ns: int | None = None
        self._accepted_submissions = 0
        self._risk_rejections = 0
        self._venue_rejections = 0
        self._cancellation_requests = 0
        self._cancellation_rejections = 0
        self._fills = 0
        self._duplicate_fills = 0
        self._unknown_order_events = 0
        self._out_of_order_events = 0
        self._invalid_fills = 0
        self._reconciliation_runs = 0
        self.ack_latencies_ns: deque[int] = deque(maxlen=100_000)
        self.fill_latencies_ns: deque[int] = deque(maxlen=100_000)
        self._new_fills: deque[FillNotice] = deque(
            maxlen=adapter.config.maximum_execution_history
        )
        self._fill_notice_overflow = False

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def active_orders(self) -> tuple[OrderRecord, ...]:
        return tuple(order for order in self.orders.values() if order.is_active)

    @property
    def counters(self) -> ExecutionCounters:
        return ExecutionCounters(
            self._accepted_submissions,
            self._risk_rejections,
            self._venue_rejections,
            self._cancellation_requests,
            self._cancellation_rejections,
            self._fills,
            self._duplicate_fills,
            self._unknown_order_events,
            self._out_of_order_events,
            self._invalid_fills,
            self._reconciliation_runs,
        )

    def take_new_fills(self) -> tuple[FillNotice, ...]:
        fills = tuple(self._new_fills)
        self._new_fills.clear()
        return fills

    @property
    def fill_notice_overflow(self) -> bool:
        return self._fill_notice_overflow

    def submit(self, order: ProposedOrder, now_ns: int) -> SubmissionResult:
        fingerprint = (
            order.symbol,
            order.side,
            order.price,
            order.quantity,
            order.quote_timestamp_ns,
        )
        previous = self._idempotency.get(order.idempotency_key)
        if previous is not None:
            if previous[0] != fingerprint:
                return SubmissionResult(
                    False,
                    None,
                    RiskRejectionReason.IDEMPOTENCY_CONFLICT.value,
                )
            return previous[1]

        if len(self.orders) >= self.adapter.config.maximum_order_history:
            return SubmissionResult(
                False,
                None,
                RiskRejectionReason.ORDER_HISTORY_LIMIT.value,
            )

        if not self._connected:
            result = SubmissionResult(
                False,
                None,
                RiskRejectionReason.EXCHANGE_DISCONNECTED.value,
                proposed_price=order.price,
                proposed_quantity=order.quantity,
            )
            self._idempotency[order.idempotency_key] = (fingerprint, result)
            return result
        risk_decision = self.risk.evaluate(order, self._risk_snapshot(now_ns))
        if not risk_decision.accepted:
            self._risk_rejections += 1
            result = SubmissionResult(
                False,
                None,
                risk_decision.reason.value,
                risk_decision,
                order.price,
                order.quantity,
            )
            self._idempotency[order.idempotency_key] = (fingerprint, result)
            return result

        client_order_id = "mm-" + hashlib.sha256(
            order.idempotency_key.encode("utf-8")
        ).hexdigest()[:24]
        record = OrderRecord(
            client_order_id=client_order_id,
            idempotency_key=order.idempotency_key,
            symbol=order.symbol,
            side=order.side,
            price=order.price,
            quantity=order.quantity,
            quote_timestamp_ns=order.quote_timestamp_ns,
            submitted_at_ns=now_ns,
        )
        self.orders[client_order_id] = record
        if not self.adapter.submit(record, now_ns):
            record.state = OrderState.REJECTED
            record.terminal_reason = "adapter rejected submission or was disconnected"
            result = SubmissionResult(
                False,
                client_order_id,
                record.terminal_reason,
                risk_decision,
                order.price,
                order.quantity,
            )
            self._idempotency[order.idempotency_key] = (fingerprint, result)
            self._venue_rejections += 1
            return result
        self._accepted_submissions += 1
        result = SubmissionResult(
            True, client_order_id, None, risk_decision, order.price, order.quantity
        )
        self._idempotency[order.idempotency_key] = (fingerprint, result)
        return result

    def request_cancel(self, client_order_id: str, now_ns: int) -> CancellationResult:
        order = self.orders.get(client_order_id)
        if order is None or not order.is_active:
            return CancellationResult(False, client_order_id, "unknown or terminal order")
        if order.state is OrderState.PENDING_CANCEL:
            return CancellationResult(False, client_order_id, "cancellation already pending")
        if not self._connected:
            self._cancellation_rejections += 1
            return CancellationResult(False, client_order_id, "exchange disconnected")
        decision = self.risk.authorize_cancellation(now_ns)
        if not decision.accepted:
            self._cancellation_rejections += 1
            logger.warning(
                "cancel rejected by risk rate limit",
                extra={"risk_event": {"order_id": client_order_id, "reason": decision.reason.value}},
            )
            return CancellationResult(False, client_order_id, decision.reason.value)
        if not self.adapter.cancel(client_order_id, now_ns):
            self._cancellation_rejections += 1
            return CancellationResult(False, client_order_id, "adapter could not send cancellation")
        order.cancel_requested_at_ns = now_ns
        order.state = OrderState.PENDING_CANCEL
        self._cancellation_requests += 1
        return CancellationResult(True, client_order_id)

    def activate_kill_switch(self, reason: str, now_ns: int) -> tuple[CancellationResult, ...]:
        self.risk.activate_kill_switch(reason, now_ns)
        return tuple(
            self.request_cancel(order.client_order_id, now_ns)
            for order in self.active_orders
        )

    def process_market(
        self,
        snapshot: BookSnapshot,
        *,
        now_ns: int,
        symbol: str = "SYNTH-USD",
        aggressor: Side | None = None,
        trade_price: Decimal | None = None,
        trade_quantity: Decimal = Decimal(0),
    ) -> tuple[ExchangeEvent, ...]:
        if now_ns < snapshot.timestamp_ns or (
            self._last_now_ns is not None and now_ns < self._last_now_ns
        ):
            self.activate_kill_switch("processing time is invalid or out of order", now_ns)
            return ()
        self._last_now_ns = now_ns
        if self._last_market_timestamp_ns is not None and (
            snapshot.timestamp_ns <= self._last_market_timestamp_ns
        ):
            self.activate_kill_switch("out-of-order market data", now_ns)
            return ()
        if now_ns - snapshot.timestamp_ns > self.risk.limits.maximum_market_data_staleness_ns:
            self.adapter.advance_time(now_ns)
            events = tuple(self.adapter.drain_events(now_ns))
            for event in events:
                self.process_event(event)
            self.activate_kill_switch("market data stale", now_ns)
            return events
        self._last_market_timestamp_ns = snapshot.timestamp_ns
        mid = (snapshot.bids[0].price + snapshot.asks[0].price) / Decimal(2)
        self.portfolio.update_mark(symbol, mid)
        self.adapter.advance_market(
            now_ns=now_ns,
            symbol=symbol,
            mid_price=mid,
            aggressor=aggressor,
            trade_price=mid if trade_price is None else trade_price,
            trade_quantity=trade_quantity,
        )
        self._cancel_expired_quotes(now_ns)
        events = tuple(self.adapter.drain_events(now_ns))
        for event in events:
            self.process_event(event)
        monitored = self.risk.monitor(self._risk_snapshot(now_ns))
        if not monitored.accepted:
            self.activate_kill_switch(
                f"{monitored.reason.value}: {monitored.message}", now_ns
            )
        return events

    def on_timer(self, now_ns: int) -> tuple[ExchangeEvent, ...]:
        """Run stale-feed, quote-expiry, and delayed-report checks without a tick."""
        if self._last_now_ns is not None and now_ns < self._last_now_ns:
            self.activate_kill_switch("timer moved backwards", now_ns)
            return ()
        self._last_now_ns = now_ns
        if self._last_market_timestamp_ns is None:
            self.activate_kill_switch("no valid market data received", now_ns)
            return ()
        self._cancel_expired_quotes(now_ns)
        events = tuple(self.adapter.drain_events(now_ns))
        for event in events:
            self.process_event(event)
        monitored = self.risk.monitor(self._risk_snapshot(now_ns))
        if not monitored.accepted:
            self.activate_kill_switch(
                f"{monitored.reason.value}: {monitored.message}", now_ns
            )
        return events

    def process_event(self, event: ExchangeEvent) -> None:
        order = self.orders.get(event.client_order_id)
        if order is None:
            self._unknown_order_events += 1
            logger.error(
                "execution event references unknown order",
                extra={"execution_event": {"order_id": event.client_order_id, "sequence": event.sequence}},
            )
            return
        out_of_order = event.sequence <= order.last_event_sequence
        if out_of_order:
            self._out_of_order_events += 1
            logger.warning(
                "out-of-order execution event",
                extra={"execution_event": {"order_id": event.client_order_id, "sequence": event.sequence}},
            )
            if event.kind is not ExchangeEventType.FILL:
                return
        else:
            order.last_event_sequence = event.sequence

        if event.kind is ExchangeEventType.FILL:
            self._apply_fill(order, event)
        elif event.kind is ExchangeEventType.ACKNOWLEDGED:
            self.ack_latencies_ns.append(
                max(0, (event.received_at_ns or event.timestamp_ns) - order.submitted_at_ns)
            )
            if order.state is OrderState.PENDING_NEW:
                order.state = OrderState.OPEN
        elif event.kind is ExchangeEventType.CANCEL_ACKNOWLEDGED:
            if order.state is not OrderState.FILLED:
                order.state = OrderState.CANCELED
                order.terminal_reason = "cancel acknowledged"
        elif event.kind is ExchangeEventType.REJECTED:
            self._venue_rejections += 1
            if order.state not in {OrderState.FILLED, OrderState.CANCELED}:
                order.state = OrderState.REJECTED
                order.terminal_reason = event.reason or "venue rejected order"
        elif event.kind is ExchangeEventType.EXPIRED:
            if order.state not in {OrderState.FILLED, OrderState.CANCELED}:
                order.state = OrderState.EXPIRED
                order.terminal_reason = event.reason or "order expired"

    def disconnect(self) -> None:
        self._connected = False
        self.adapter.disconnect()
        logger.warning("simulated exchange disconnected")

    def reconnect(self, now_ns: int | None = None) -> ReconciliationResult:
        remote = self.adapter.reconnect(now_ns)
        self._connected = remote.exchange_connected
        result = self.reconcile(remote, now_ns=now_ns)
        delivery_time_ns = remote.timestamp_ns if now_ns is None else now_ns
        for event in self.adapter.drain_events(delivery_time_ns):
            self.process_event(event)
        monitored = self.risk.monitor(self._risk_snapshot(delivery_time_ns))
        if not monitored.accepted:
            self.activate_kill_switch(
                f"{monitored.reason.value}: {monitored.message}", delivery_time_ns
            )
        return result

    def reconcile(
        self, remote: ReconciliationSnapshot, *, now_ns: int | None = None
    ) -> ReconciliationResult:
        if not remote.exchange_connected:
            raise RuntimeError("cannot reconcile while the venue is disconnected")
        reconciled_at = remote.timestamp_ns if now_ns is None else now_ns
        if reconciled_at < remote.timestamp_ns:
            raise ValueError("reconciliation time cannot precede the venue snapshot")
        remote_by_id = {item.client_order_id: item for item in remote.order_history}
        active_remote_ids = {item.client_order_id for item in remote.open_orders}
        local_active = {order.client_order_id: order for order in self.active_orders}
        missing = 0
        for client_order_id, local in local_active.items():
            if client_order_id not in active_remote_ids and client_order_id not in remote_by_id:
                local.state = OrderState.CANCELED
                local.terminal_reason = "not present in authoritative venue snapshot"
                missing += 1
        adopted = 0
        for client_order_id, venue in remote_by_id.items():
            local = self.orders.get(client_order_id)
            if local is None:
                local = OrderRecord(
                    client_order_id=venue.client_order_id,
                    idempotency_key=venue.idempotency_key,
                    symbol=venue.symbol,
                    side=venue.side,
                    price=venue.price,
                    quantity=venue.quantity,
                    quote_timestamp_ns=venue.quote_timestamp_ns,
                    submitted_at_ns=venue.submitted_at_ns,
                    state=venue.state,
                    filled_quantity=venue.filled_quantity,
                    average_fill_price=venue.average_fill_price,
                )
                self.orders[client_order_id] = local
                adopted += int(client_order_id in active_remote_ids)
            else:
                local.state = venue.state
                local.filled_quantity = venue.filled_quantity
                local.average_fill_price = venue.average_fill_price
                local.price = venue.price
                local.quantity = venue.quantity
            if client_order_id not in active_remote_ids and local.is_active:
                local.state = venue.state
            fingerprint = (
                venue.symbol,
                venue.side,
                venue.price,
                venue.quantity,
                venue.quote_timestamp_ns,
            )
            self._idempotency.setdefault(
                venue.idempotency_key,
                (
                    fingerprint,
                    SubmissionResult(
                        True,
                        client_order_id,
                        None,
                        proposed_price=venue.price,
                        proposed_quantity=venue.quantity,
                    ),
                ),
            )
        for fill in remote.fills:
            if fill.execution_id not in self._seen_execution_ids:
                if len(self._new_fills) == self._new_fills.maxlen:
                    self._fill_notice_overflow = True
                self._new_fills.append(fill)
                self._seen_execution_ids.add(fill.execution_id)
                self._fills += 1
        self._seen_execution_ids.update(remote.execution_ids)
        self.portfolio.reconcile(
            dict(remote.positions),
            dict(remote.marks),
            dict(remote.average_cost),
            remote.cash,
            remote.realized_pnl,
            remote.fees_paid,
            remote.session_start_equity,
            remote.peak_equity,
        )
        self._last_market_timestamp_ns = max(
            self._last_market_timestamp_ns or 0, remote.timestamp_ns
        )
        self._last_now_ns = max(self._last_now_ns or 0, reconciled_at)
        self._last_reconciliation_timestamp_ns = max(
            reconciled_at,
            self._last_reconciliation_timestamp_ns or 0,
        )
        self._reconciliation_runs += 1
        logger.info(
            "exchange reconciliation completed",
            extra={
                "execution_event": {
                    "adopted_orders": adopted,
                    "closed_missing_orders": missing,
                    "positions": {key: str(value) for key, value in remote.positions.items()},
                }
            },
        )
        return ReconciliationResult(
            adopted, missing, dict(remote.positions), len(remote.execution_ids)
        )

    def reset_kill_switch(self) -> None:
        activated = self.risk.kill_switch.activated_at_ns
        self.risk.reset_kill_switch(
            reconciled=(
                self._last_reconciliation_timestamp_ns is not None
                and activated is not None
                and self._last_reconciliation_timestamp_ns >= activated
            ),
            open_order_count=len(self.active_orders),
        )

    def _risk_snapshot(self, now_ns: int) -> RiskSnapshot:
        if self._last_market_timestamp_ns is None:
            market_timestamp = now_ns
        else:
            market_timestamp = self._last_market_timestamp_ns
        open_orders = tuple(
            OrderExposure(
                order.symbol,
                order.side,
                order.price,
                order.remaining_quantity,
            )
            for order in self.active_orders
        )
        return RiskSnapshot(
            now_ns=now_ns,
            market_timestamp_ns=market_timestamp,
            positions=dict(self.portfolio.positions),
            marks=dict(self.portfolio.marks),
            open_orders=open_orders,
            equity=self.portfolio.equity,
            session_start_equity=self.portfolio.session_start_equity,
            peak_equity=self.portfolio.peak_equity,
        )

    def _apply_fill(self, order: OrderRecord, event: ExchangeEvent) -> None:
        if event.execution_id is None or event.execution_id in self._seen_execution_ids:
            self._duplicate_fills += 1
            return
        quantity, price = event.fill_quantity, event.fill_price
        if (
            quantity is None
            or price is None
            or not quantity.is_finite()
            or not price.is_finite()
            or quantity <= 0
            or price <= 0
            or quantity > order.remaining_quantity
        ):
            self._invalid_fills += 1
            logger.error(
                "invalid execution fill ignored",
                extra={"execution_event": {"order_id": order.client_order_id, "execution_id": event.execution_id}},
            )
            return
        previous_filled = order.filled_quantity
        new_filled = previous_filled + quantity
        order.average_fill_price = (
            order.average_fill_price * previous_filled + price * quantity
        ) / new_filled
        order.filled_quantity = new_filled
        fee = quantity * price * self.adapter.config.maker_fee_fraction
        self.portfolio.apply_fill(order.symbol, order.side, quantity, price, fee)
        self._seen_execution_ids.add(event.execution_id)
        self._fills += 1
        self.fill_latencies_ns.append(
            max(0, (event.received_at_ns or event.timestamp_ns) - order.submitted_at_ns)
        )
        notice = FillNotice(
            event.execution_id,
            order.client_order_id,
            order.symbol,
            order.side,
            price,
            quantity,
            event.timestamp_ns,
            event.reference_mid or price,
        )
        self._queue_fill_notice(notice)
        if order.filled_quantity >= order.quantity:
            order.state = OrderState.FILLED
            order.terminal_reason = "fully filled"
        elif order.state not in {OrderState.CANCELED, OrderState.EXPIRED, OrderState.REJECTED}:
            order.state = (
                OrderState.PENDING_CANCEL
                if order.cancel_requested_at_ns is not None
                else OrderState.PARTIALLY_FILLED
            )

    def _cancel_expired_quotes(self, now_ns: int) -> None:
        max_age = self.risk.limits.maximum_quote_age_ns
        for order in self.active_orders:
            if now_ns - order.quote_timestamp_ns > max_age:
                self.request_cancel(order.client_order_id, now_ns)

    def _queue_fill_notice(self, fill: FillNotice) -> None:
        if len(self._new_fills) == self._new_fills.maxlen:
            self._fill_notice_overflow = True
        self._new_fills.append(fill)

