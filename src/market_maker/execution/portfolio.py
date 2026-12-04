"""Deterministic multi-instrument cash, position, and PnL accounting."""

from __future__ import annotations

from decimal import Decimal

from market_maker.risk.models import Side


class Portfolio:
    def __init__(self, initial_cash: Decimal) -> None:
        if not isinstance(initial_cash, Decimal) or not initial_cash.is_finite() or initial_cash <= 0:
            raise ValueError("initial_cash must be a finite positive Decimal")
        self.initial_cash = initial_cash
        self.cash = initial_cash
        self.positions: dict[str, Decimal] = {}
        self.average_cost: dict[str, Decimal] = {}
        self.marks: dict[str, Decimal] = {}
        self.realized_pnl = Decimal(0)
        self.fees_paid = Decimal(0)
        self.session_start_equity = initial_cash
        self.peak_equity = initial_cash

    @property
    def equity(self) -> Decimal:
        market_value = sum(
            (quantity * self.marks.get(symbol, self.average_cost.get(symbol, Decimal(0)))
             for symbol, quantity in self.positions.items()),
            Decimal(0),
        )
        return self.cash + market_value

    @property
    def gross_exposure(self) -> Decimal:
        return sum(
            (abs(quantity * self.marks.get(symbol, self.average_cost.get(symbol, Decimal(0))))
             for symbol, quantity in self.positions.items()),
            Decimal(0),
        )

    @property
    def net_pnl(self) -> Decimal:
        return self.equity - self.initial_cash

    @property
    def gross_pnl(self) -> Decimal:
        return self.net_pnl + self.fees_paid

    @property
    def unrealized_pnl(self) -> Decimal:
        return self.net_pnl - self.realized_pnl

    def update_mark(self, symbol: str, mark: Decimal) -> None:
        if not mark.is_finite() or mark <= 0:
            raise ValueError("mark must be finite and positive")
        self.marks[symbol] = mark
        self.peak_equity = max(self.peak_equity, self.equity)

    def apply_fill(
        self,
        symbol: str,
        side: Side,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal = Decimal(0),
    ) -> None:
        if quantity <= 0 or price <= 0 or fee < 0:
            raise ValueError("fill quantity/price must be positive and fee nonnegative")
        signed_quantity = quantity * side.sign
        old_position = self.positions.get(symbol, Decimal(0))
        new_position = old_position + signed_quantity
        average_cost = self.average_cost.get(symbol, Decimal(0))

        if old_position == 0 or (old_position > 0) == (signed_quantity > 0):
            total_cost = abs(old_position) * average_cost + quantity * price
            new_average_cost = total_cost / abs(new_position)
        else:
            closed_quantity = min(abs(old_position), quantity)
            direction = Decimal(1) if old_position > 0 else Decimal(-1)
            self.realized_pnl += closed_quantity * (price - average_cost) * direction
            if new_position == 0:
                new_average_cost = Decimal(0)
            elif (new_position > 0) != (old_position > 0):
                new_average_cost = price
            else:
                new_average_cost = average_cost

        self.cash -= signed_quantity * price + fee
        self.fees_paid += fee
        self.positions[symbol] = new_position
        self.average_cost[symbol] = new_average_cost
        self.marks.setdefault(symbol, price)
        self.peak_equity = max(self.peak_equity, self.equity)

    def reconcile(
        self,
        positions: dict[str, Decimal],
        marks: dict[str, Decimal],
        average_cost: dict[str, Decimal],
        cash: Decimal,
        realized_pnl: Decimal,
        fees_paid: Decimal,
        session_start_equity: Decimal,
        peak_equity: Decimal,
    ) -> None:
        if not cash.is_finite():
            raise ValueError("reconciled cash must be finite")
        self.positions = {symbol: quantity for symbol, quantity in positions.items() if quantity != 0}
        self.marks.update(marks)
        self.average_cost = dict(average_cost)
        self.cash = cash
        self.realized_pnl = realized_pnl
        self.fees_paid = fees_paid
        self.session_start_equity = session_start_equity
        self.peak_equity = peak_equity

    def begin_session(self) -> None:
        self.session_start_equity = self.equity
        self.peak_equity = self.equity

