"""FIFO position-lot holding-time analytics for backtests."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal

from market_maker.execution.models import FillNotice


@dataclass(slots=True)
class _Lot:
    signed_quantity: Decimal
    opened_at_ns: int


class HoldingTimeTracker:
    """Match opposing fills FIFO; retain open lots and aggregate closed time."""

    def __init__(self) -> None:
        self._lots: dict[str, deque[_Lot]] = defaultdict(deque)
        self._weighted_holding_ns = Decimal(0)
        self._closed_quantity = Decimal(0)

    def add_fills(self, fills: tuple[FillNotice, ...] | list[FillNotice]) -> None:
        for fill in sorted(fills, key=lambda item: (item.timestamp_ns, item.execution_id)):
            self._apply(fill)

    @property
    def average_holding_time_ns(self) -> Decimal | None:
        if self._closed_quantity == 0:
            return None
        return self._weighted_holding_ns / self._closed_quantity

    @property
    def open_lot_count(self) -> int:
        return sum(len(lots) for lots in self._lots.values())

    def _apply(self, fill: FillNotice) -> None:
        signed = fill.quantity * fill.side.sign
        lots = self._lots[fill.symbol]
        remaining = abs(signed)
        while remaining > 0 and lots and (lots[0].signed_quantity > 0) != (signed > 0):
            lot = lots[0]
            matched = min(abs(lot.signed_quantity), remaining)
            duration = max(0, fill.timestamp_ns - lot.opened_at_ns)
            self._weighted_holding_ns += matched * duration
            self._closed_quantity += matched
            remaining -= matched
            lot.signed_quantity += matched if lot.signed_quantity < 0 else -matched
            if lot.signed_quantity == 0:
                lots.popleft()
        if remaining > 0:
            lots.append(_Lot(remaining if signed > 0 else -remaining, fill.timestamp_ns))

