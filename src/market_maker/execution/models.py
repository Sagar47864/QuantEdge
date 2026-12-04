"""Explicit order, report, and reconciliation state types."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Mapping

from market_maker.risk.models import ProposedOrder, Side


class OrderState(StrEnum):
    PENDING_NEW = "pending_new"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    PENDING_CANCEL = "pending_cancel"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ExchangeEventType(StrEnum):
    ACKNOWLEDGED = "acknowledged"
    FILL = "fill"
    CANCEL_ACKNOWLEDGED = "cancel_acknowledged"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass(slots=True)
class OrderRecord:
    client_order_id: str
    idempotency_key: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal
    quote_timestamp_ns: int
    submitted_at_ns: int
    state: OrderState = OrderState.PENDING_NEW
    filled_quantity: Decimal = Decimal(0)
    average_fill_price: Decimal = Decimal(0)
    last_event_sequence: int = -1
    cancel_requested_at_ns: int | None = None
    terminal_reason: str | None = None

    @property
    def remaining_quantity(self) -> Decimal:
        return max(Decimal(0), self.quantity - self.filled_quantity)

    @property
    def is_active(self) -> bool:
        return self.state in {
            OrderState.PENDING_NEW,
            OrderState.OPEN,
            OrderState.PARTIALLY_FILLED,
            OrderState.PENDING_CANCEL,
        } and self.remaining_quantity > 0


@dataclass(frozen=True, slots=True)
class ExchangeEvent:
    sequence: int
    client_order_id: str
    kind: ExchangeEventType
    timestamp_ns: int
    execution_id: str | None = None
    fill_quantity: Decimal | None = None
    fill_price: Decimal | None = None
    reason: str | None = None
    received_at_ns: int | None = None
    reference_mid: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RemoteOrderSnapshot:
    client_order_id: str
    idempotency_key: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal
    filled_quantity: Decimal
    average_fill_price: Decimal
    quote_timestamp_ns: int
    submitted_at_ns: int
    state: OrderState


@dataclass(frozen=True, slots=True)
class ReconciliationSnapshot:
    timestamp_ns: int
    positions: Mapping[str, Decimal]
    marks: Mapping[str, Decimal]
    average_cost: Mapping[str, Decimal]
    cash: Decimal
    realized_pnl: Decimal
    fees_paid: Decimal
    session_start_equity: Decimal
    peak_equity: Decimal
    open_orders: tuple[RemoteOrderSnapshot, ...]
    order_history: tuple[RemoteOrderSnapshot, ...]
    fills: tuple[FillNotice, ...]
    execution_ids: frozenset[str]
    exchange_connected: bool


@dataclass(frozen=True, slots=True)
class FillNotice:
    execution_id: str
    client_order_id: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal
    timestamp_ns: int
    reference_mid: Decimal


@dataclass(frozen=True, slots=True)
class SubmissionResult:
    accepted: bool
    client_order_id: str | None
    reason: str | None
    risk_decision: object | None = None
    proposed_price: Decimal | None = None
    proposed_quantity: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class CancellationResult:
    accepted: bool
    client_order_id: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    adopted_remote_orders: int
    canceled_missing_orders: int
    positions_reset: Mapping[str, Decimal] = field(default_factory=dict)
    execution_ids_loaded: int = 0

