"""Validated, exchange-neutral order-book models.

These models are an internal boundary only. They do not describe the Yubi
simulator's event or order schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


class MarketDataError(ValueError):
    """Raised when market data is malformed or internally inconsistent."""


def _require_nonnegative_integer(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise MarketDataError(f"{name} must be a nonnegative integer")


def _require_positive_decimal(value: Decimal, name: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise MarketDataError(f"{name} must be a finite positive Decimal")


@dataclass(frozen=True, slots=True)
class BookLevel:
    """One displayed price level, in normalized units after adaptation.

    Quantities are stored as Decimal so fractional contracts can be represented
    without assuming an exchange's lot size. Integer input is normalized for
    convenience.
    """

    price: Decimal
    quantity: Decimal | int

    def __post_init__(self) -> None:
        _require_positive_decimal(self.price, "price")
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, (int, Decimal)):
            raise MarketDataError("quantity must be a positive Decimal or integer")
        quantity = Decimal(self.quantity) if isinstance(self.quantity, int) else self.quantity
        _require_positive_decimal(quantity, "quantity")
        object.__setattr__(self, "quantity", quantity)


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    """A point-in-time, price-prioritized view of both sides of a book.

    ``timestamp_ns`` is a nonnegative event-time value. Its epoch and source
    clock are intentionally left to the eventual exchange adapter.
    """

    timestamp_ns: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    sequence: int | None = None

    def __post_init__(self) -> None:
        _require_nonnegative_integer(self.timestamp_ns, "timestamp_ns")
        if self.sequence is not None:
            _require_nonnegative_integer(self.sequence, "sequence")
        if not isinstance(self.bids, tuple) or not isinstance(self.asks, tuple):
            raise MarketDataError("bids and asks must be tuples of BookLevel")
        if not self.bids or not self.asks:
            raise MarketDataError("both sides of the book must be nonempty")
        if not all(isinstance(level, BookLevel) for level in self.bids + self.asks):
            raise MarketDataError("book sides may contain only BookLevel values")
        if any(left.price <= right.price for left, right in zip(self.bids, self.bids[1:])):
            raise MarketDataError("bids must be strictly descending by price")
        if any(left.price >= right.price for left, right in zip(self.asks, self.asks[1:])):
            raise MarketDataError("asks must be strictly ascending by price")
        if self.bids[0].price >= self.asks[0].price:
            raise MarketDataError("best bid must be below best ask")
