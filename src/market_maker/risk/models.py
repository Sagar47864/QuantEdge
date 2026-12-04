"""Typed order and risk contracts shared by risk and execution layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Mapping


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> Decimal:
        return Decimal(1) if self is Side.BUY else Decimal(-1)


class RiskRejectionReason(StrEnum):
    KILL_SWITCH = "kill_switch_active"
    INVALID_ORDER = "invalid_order"
    QUOTE_TOO_OLD = "quote_too_old"
    MARKET_DATA_STALE = "market_data_stale"
    POSITION_LIMIT = "position_limit"
    ORDER_QUANTITY_LIMIT = "order_quantity_limit"
    ORDER_NOTIONAL_LIMIT = "order_notional_limit"
    GROSS_EXPOSURE_LIMIT = "gross_exposure_limit"
    DAILY_LOSS_LIMIT = "daily_loss_limit"
    DRAWDOWN_LIMIT = "drawdown_limit"
    OUTSTANDING_ORDER_LIMIT = "outstanding_order_limit"
    ORDER_HISTORY_LIMIT = "order_history_limit"
    INVENTORY_CONCENTRATION_LIMIT = "inventory_concentration_limit"
    SUBMISSION_RATE_LIMIT = "submission_rate_limit"
    CANCELLATION_RATE_LIMIT = "cancellation_rate_limit"
    EXCHANGE_DISCONNECTED = "exchange_disconnected"
    IDEMPOTENCY_CONFLICT = "idempotency_key_conflict"


@dataclass(frozen=True, slots=True)
class ProposedOrder:
    idempotency_key: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal
    quote_timestamp_ns: int

    def __post_init__(self) -> None:
        if not self.idempotency_key or len(self.idempotency_key) > 200:
            raise ValueError("idempotency_key must contain 1 to 200 characters")
        if not self.symbol or len(self.symbol) > 64:
            raise ValueError("symbol must contain 1 to 64 characters")
        if not isinstance(self.side, Side):
            raise ValueError("side must be a Side")
        for name in ("price", "quantity"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite positive Decimal")
        if (
            isinstance(self.quote_timestamp_ns, bool)
            or not isinstance(self.quote_timestamp_ns, int)
            or self.quote_timestamp_ns < 0
        ):
            raise ValueError("quote_timestamp_ns must be a nonnegative integer")

    @property
    def notional(self) -> Decimal:
        return self.price * self.quantity


@dataclass(frozen=True, slots=True)
class OrderExposure:
    symbol: str
    side: Side
    price: Decimal
    remaining_quantity: Decimal

    @property
    def notional(self) -> Decimal:
        return self.price * self.remaining_quantity


@dataclass(frozen=True, slots=True)
class RiskLimits:
    maximum_absolute_inventory: Decimal = Decimal("10")
    maximum_order_quantity: Decimal = Decimal("3")
    maximum_order_notional: Decimal = Decimal("1000")
    maximum_gross_exposure: Decimal = Decimal("5000")
    maximum_daily_loss: Decimal = Decimal("250")
    maximum_drawdown_fraction: Decimal = Decimal("0.10")
    maximum_outstanding_orders: int = 20
    maximum_quote_age_ns: int = 2_000_000_000
    maximum_market_data_staleness_ns: int = 1_000_000_000
    maximum_submissions_per_window: int = 100
    maximum_cancellations_per_window: int = 100
    rate_window_ns: int = 1_000_000_000
    maximum_inventory_concentration: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        positive = (
            "maximum_absolute_inventory",
            "maximum_order_quantity",
            "maximum_order_notional",
            "maximum_gross_exposure",
            "maximum_daily_loss",
        )
        for name in positive:
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite positive Decimal")
        drawdown = self.maximum_drawdown_fraction
        if not isinstance(drawdown, Decimal) or not drawdown.is_finite() or not (0 < drawdown <= 1):
            raise ValueError("maximum_drawdown_fraction must be in (0, 1]")
        concentration = self.maximum_inventory_concentration
        if not isinstance(concentration, Decimal) or not concentration.is_finite() or not (0 < concentration <= 1):
            raise ValueError("maximum_inventory_concentration must be in (0, 1]")
        for name in (
            "maximum_outstanding_orders",
            "maximum_quote_age_ns",
            "maximum_market_data_staleness_ns",
            "maximum_submissions_per_window",
            "maximum_cancellations_per_window",
            "rate_window_ns",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    now_ns: int
    market_timestamp_ns: int
    positions: Mapping[str, Decimal]
    marks: Mapping[str, Decimal]
    open_orders: tuple[OrderExposure, ...]
    equity: Decimal
    session_start_equity: Decimal
    peak_equity: Decimal

    def __post_init__(self) -> None:
        if self.now_ns < 0 or self.market_timestamp_ns < 0:
            raise ValueError("risk snapshot timestamps must be nonnegative")
        for name in ("equity", "session_start_equity", "peak_equity"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")


@dataclass(frozen=True, slots=True)
class RiskDecision:
    accepted: bool
    reason: RiskRejectionReason | None = None
    message: str = ""
    metrics: Mapping[str, Decimal | int | str] = field(default_factory=dict)
