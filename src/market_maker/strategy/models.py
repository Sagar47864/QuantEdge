"""Shared validated contracts for the exchange-independent strategy."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .fair_value import FairValueEstimate

_MAX_STEP_ROUNDING_DIGITS = 10_000


class StrategyInputError(ValueError):
    """Raised when strategy inputs cannot produce a sound decision."""


def as_decimal(value: Decimal | int | str, name: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise StrategyInputError(f"{name} must not be a bool or binary float")
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except Exception as exc:
        raise StrategyInputError(f"{name} must be a decimal number") from exc
    if not result.is_finite():
        raise StrategyInputError(f"{name} must be finite")
    return result


def require_positive(value: Decimal, name: str, *, allow_zero: bool = False) -> Decimal:
    if not value.is_finite() or (value < 0 if allow_zero else value <= 0):
        qualifier = "nonnegative" if allow_zero else "positive"
        raise StrategyInputError(f"{name} must be finite and {qualifier}")
    return value


def finite_float(
    value: float,
    name: str,
    *,
    allow_negative: bool = True,
    allow_zero: bool = True,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise StrategyInputError(f"{name} must be a finite number")
    try:
        converted = float(value)
    except OverflowError as exc:
        raise StrategyInputError(f"{name} must be finite") from exc
    if not math.isfinite(converted):
        raise StrategyInputError(f"{name} must be finite")
    if not allow_negative and (converted < 0 if allow_zero else converted <= 0):
        qualifier = "nonnegative" if allow_zero else "positive"
        raise StrategyInputError(f"{name} must be finite and {qualifier}")
    return converted


def floor_to_step(value: Decimal, step: Decimal, precision: int = 28) -> Decimal:
    del precision  # Kept for compatibility; exact integer arithmetic needs no context.
    return _round_to_step(value, step, round_up=False)


def ceil_to_step(value: Decimal, step: Decimal, precision: int = 28) -> Decimal:
    del precision  # Kept for compatibility; exact integer arithmetic needs no context.
    return _round_to_step(value, step, round_up=True)


def _round_to_step(value: Decimal, step: Decimal, *, round_up: bool) -> Decimal:
    if not value.is_finite() or not step.is_finite() or step <= 0:
        raise StrategyInputError("value must be finite and step must be finite and positive")
    value_tuple = value.as_tuple()
    step_tuple = step.as_tuple()
    if (
        len(value_tuple.digits) > _MAX_STEP_ROUNDING_DIGITS
        or len(step_tuple.digits) > _MAX_STEP_ROUNDING_DIGITS
        or abs(value_tuple.exponent) > _MAX_STEP_ROUNDING_DIGITS
        or abs(step_tuple.exponent) > _MAX_STEP_ROUNDING_DIGITS
        or abs(value_tuple.exponent - step_tuple.exponent) > _MAX_STEP_ROUNDING_DIGITS
    ):
        raise StrategyInputError("value or step exceeds the supported exact-rounding range")

    value_numerator, value_denominator = value.as_integer_ratio()
    step_numerator, step_denominator = step.as_integer_ratio()
    numerator = value_numerator * step_denominator
    denominator = value_denominator * step_numerator
    quotient, remainder = divmod(numerator, denominator)
    if round_up and remainder:
        quotient += 1

    sign, digits, exponent = step_tuple
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    product = quotient * coefficient
    result_sign = sign ^ int(product < 0)
    result_digits = Decimal(abs(product)).as_tuple().digits
    return Decimal((result_sign, result_digits, exponent))


@dataclass(frozen=True, slots=True)
class InstrumentRules:
    """Price tick and size lot required to form exchange-valid quote intents."""

    tick_size: Decimal
    lot_size: Decimal

    def __post_init__(self) -> None:
        tick_size = as_decimal(self.tick_size, "tick_size")
        lot_size = as_decimal(self.lot_size, "lot_size")
        object.__setattr__(self, "tick_size", require_positive(tick_size, "tick_size"))
        object.__setattr__(self, "lot_size", require_positive(lot_size, "lot_size"))


@dataclass(frozen=True, slots=True)
class ExposureState:
    """Known inventory and remaining working-order exposure.

    ``None`` means that working-order exposure is unknown; quoting then fails
    closed. Explicit zero means the caller has confirmed no working quantity.
    """

    inventory: Decimal
    working_bid_quantity: Decimal | None
    working_ask_quantity: Decimal | None

    def __post_init__(self) -> None:
        inventory = as_decimal(self.inventory, "inventory")
        object.__setattr__(self, "inventory", inventory)
        for name in ("working_bid_quantity", "working_ask_quantity"):
            value = getattr(self, name)
            if value is not None:
                normalized = require_positive(as_decimal(value, name), name, allow_zero=True)
                object.__setattr__(self, name, normalized)

    @property
    def is_complete(self) -> bool:
        return self.working_bid_quantity is not None and self.working_ask_quantity is not None


class NonQuoteReason(StrEnum):
    MISSING_MARKET_DATA = "missing_market_data"
    INVALID_MARKET_DATA = "invalid_market_data"
    MARKET_STATE_MISMATCH = "market_state_mismatch"
    MISSING_INSTRUMENT_RULES = "missing_instrument_rules"
    INCOMPLETE_EXPOSURE = "incomplete_exposure"
    INVALID_NUMERIC_INPUT = "invalid_numeric_input"
    INVALID_PRICING = "invalid_pricing"
    NO_POSITION_CAPACITY = "no_position_capacity"
    NO_VALID_QUOTES = "no_valid_quotes"


@dataclass(frozen=True, slots=True)
class QuoteRequest:
    """Inputs for one deterministic quote decision."""

    snapshot: object | None
    market_state: object | None
    exposure: ExposureState | None
    instrument_rules: InstrumentRules | None
    remaining_horizon_updates: float | None = None
    fee_fraction_per_side: Decimal | None = None
    toxicity_fraction_per_side: Decimal | None = None
    previous_half_spread: Decimal | None = None


@dataclass(frozen=True, slots=True)
class TradingDecision:
    """Validated internal quote intent; contains no exchange commands."""

    timestamp_ns: int | None
    bid_price: Decimal | None
    ask_price: Decimal | None
    bid_quantity: Decimal
    ask_quantity: Decimal
    fair_value: Decimal | None
    reservation_price: Decimal | None
    applied_half_spread: Decimal | None
    signals: FairValueEstimate | None
    no_quote_reason: NonQuoteReason | None = None
    diagnostic: str | None = None
    spread_components: tuple[tuple[str, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if self.timestamp_ns is not None and (
            isinstance(self.timestamp_ns, bool)
            or not isinstance(self.timestamp_ns, int)
            or self.timestamp_ns < 0
        ):
            raise StrategyInputError("timestamp_ns must be a nonnegative integer or None")
        for name in ("bid_quantity", "ask_quantity"):
            value = as_decimal(getattr(self, name), name)
            object.__setattr__(self, name, require_positive(value, name, allow_zero=True))
        if self.no_quote_reason is not None:
            if any(value is not None for value in (self.bid_price, self.ask_price)) or (
                self.bid_quantity != 0 or self.ask_quantity != 0
            ):
                raise StrategyInputError("non-quoting decisions cannot carry executable prices or size")
            return
        for name in ("bid_price", "ask_price"):
            value = getattr(self, name)
            if value is not None:
                normalized = require_positive(as_decimal(value, name), name)
                object.__setattr__(self, name, normalized)
        for name in ("fair_value", "reservation_price"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, require_positive(as_decimal(value, name), name))
        if self.applied_half_spread is not None:
            half_spread = as_decimal(self.applied_half_spread, "applied_half_spread")
            object.__setattr__(
                self,
                "applied_half_spread",
                require_positive(half_spread, "applied_half_spread", allow_zero=True),
            )
        if self.bid_price is None and self.ask_price is None:
            raise StrategyInputError("a quoting decision must contain at least one quote side")
        if self.bid_quantity > 0 and self.bid_price is None:
            raise StrategyInputError("positive bid quantity requires a bid price")
        if self.ask_quantity > 0 and self.ask_price is None:
            raise StrategyInputError("positive ask quantity requires an ask price")
        if self.bid_quantity == 0 and self.bid_price is not None:
            raise StrategyInputError("zero bid quantity cannot carry a bid price")
        if self.ask_quantity == 0 and self.ask_price is not None:
            raise StrategyInputError("zero ask quantity cannot carry an ask price")
        if self.bid_price is not None and self.ask_price is not None and self.bid_price >= self.ask_price:
            raise StrategyInputError("bid price must be strictly below ask price")

    @property
    def is_quoting(self) -> bool:
        return self.no_quote_reason is None
