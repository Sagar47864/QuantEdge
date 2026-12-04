"""Fail-closed pre-trade risk gate and kill switch."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
import logging

from .models import (
    OrderExposure,
    ProposedOrder,
    RiskDecision,
    RiskLimits,
    RiskRejectionReason,
    RiskSnapshot,
    Side,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    active: bool
    reason: str | None
    activated_at_ns: int | None


class RiskManager:
    """Checks each proposed order against portfolio, market, and rate limits."""

    def __init__(self, limits: RiskLimits | None = None) -> None:
        self.limits = limits or RiskLimits()
        self._submission_times: deque[int] = deque()
        self._cancellation_times: deque[int] = deque()
        self._kill_switch = KillSwitchState(False, None, None)

    @property
    def kill_switch(self) -> KillSwitchState:
        return self._kill_switch

    def activate_kill_switch(self, reason: str, now_ns: int) -> KillSwitchState:
        if not reason.strip():
            raise ValueError("kill-switch reason cannot be empty")
        if now_ns < 0:
            raise ValueError("now_ns must be nonnegative")
        self._kill_switch = KillSwitchState(True, reason, now_ns)
        logger.critical(
            "kill switch activated",
            extra={"risk_event": {"reason": reason, "timestamp_ns": now_ns}},
        )
        return self._kill_switch

    def reset_kill_switch(self, *, reconciled: bool, open_order_count: int) -> None:
        if not self._kill_switch.active:
            return
        if not reconciled or open_order_count != 0:
            raise ValueError("reset requires reconciled state and no outstanding orders")
        self._kill_switch = KillSwitchState(False, None, None)
        logger.warning("kill switch reset after reconciliation")

    def evaluate(self, order: ProposedOrder, state: RiskSnapshot) -> RiskDecision:
        self._prune(self._submission_times, state.now_ns)
        rejection = self._check(order, state)
        if rejection is not None:
            reason, message, metrics = rejection
            decision = RiskDecision(False, reason, message, metrics)
            logger.warning(
                "order rejected by risk gate",
                extra={
                    "risk_event": {
                        "reason": reason.value,
                        "message": message,
                        "symbol": order.symbol,
                        "side": order.side.value,
                        "price": str(order.price),
                        "quantity": str(order.quantity),
                        "timestamp_ns": state.now_ns,
                        "metrics": {key: str(value) for key, value in metrics.items()},
                    }
                },
            )
            return decision
        self._submission_times.append(state.now_ns)
        return RiskDecision(True, metrics={"order_notional": order.notional})

    def authorize_cancellation(self, now_ns: int) -> RiskDecision:
        self._prune(self._cancellation_times, now_ns)
        if len(self._cancellation_times) >= self.limits.maximum_cancellations_per_window:
            return RiskDecision(
                False,
                RiskRejectionReason.CANCELLATION_RATE_LIMIT,
                "cancellation rate limit reached",
                {"recent_cancellations": len(self._cancellation_times)},
            )
        self._cancellation_times.append(now_ns)
        return RiskDecision(True)

    def monitor(self, state: RiskSnapshot) -> RiskDecision:
        """Continuously detect breaches caused by marks, fills, or reconciliation."""
        limits = self.limits
        if state.now_ns - state.market_timestamp_ns > limits.maximum_market_data_staleness_ns:
            return self._monitored_breach(
                RiskRejectionReason.MARKET_DATA_STALE,
                "market data exceeded the staleness limit",
                {"market_age_ns": state.now_ns - state.market_timestamp_ns},
            )
        for symbol, quantity in state.positions.items():
            if abs(quantity) > limits.maximum_absolute_inventory:
                return self._monitored_breach(
                    RiskRejectionReason.POSITION_LIMIT,
                    "filled or reconciled inventory exceeds the position limit",
                    {"symbol": symbol, "position": quantity},
                )
        symbols = set(state.positions) | {item.symbol for item in state.open_orders}
        for symbol in symbols:
            position = state.positions.get(symbol, Decimal(0))
            buy_open = sum(
                (item.remaining_quantity for item in state.open_orders
                 if item.symbol == symbol and item.side is Side.BUY),
                Decimal(0),
            )
            sell_open = sum(
                (item.remaining_quantity for item in state.open_orders
                 if item.symbol == symbol and item.side is Side.SELL),
                Decimal(0),
            )
            if (
                position + buy_open > limits.maximum_absolute_inventory
                or position - sell_open < -limits.maximum_absolute_inventory
            ):
                return self._monitored_breach(
                    RiskRejectionReason.POSITION_LIMIT,
                    "working orders can breach the absolute position limit",
                    {
                        "symbol": symbol,
                        "worst_long": position + buy_open,
                        "worst_short": position - sell_open,
                    },
                )
        gross_by_symbol: dict[str, Decimal] = {}
        for symbol, quantity in state.positions.items():
            mark = state.marks.get(symbol)
            if quantity != 0 and (mark is None or mark <= 0 or not mark.is_finite()):
                return self._monitored_breach(
                    RiskRejectionReason.MARKET_DATA_STALE,
                    "held instrument has no valid mark",
                    {"symbol": symbol},
                )
            if mark is not None:
                gross_by_symbol[symbol] = abs(quantity * mark)
        for item in state.open_orders:
            gross_by_symbol[item.symbol] = (
                gross_by_symbol.get(item.symbol, Decimal(0)) + item.notional
            )
        gross = sum(gross_by_symbol.values(), Decimal(0))
        if gross > limits.maximum_gross_exposure:
            return self._monitored_breach(
                RiskRejectionReason.GROSS_EXPOSURE_LIMIT,
                "live gross exposure exceeds its limit",
                {"gross_exposure": gross},
            )
        if len(state.open_orders) > limits.maximum_outstanding_orders:
            return self._monitored_breach(
                RiskRejectionReason.OUTSTANDING_ORDER_LIMIT,
                "live outstanding order count exceeds its limit",
                {"open_orders": len(state.open_orders)},
            )
        daily_loss = max(Decimal(0), state.session_start_equity - state.equity)
        if daily_loss >= limits.maximum_daily_loss:
            return self._monitored_breach(
                RiskRejectionReason.DAILY_LOSS_LIMIT,
                "daily loss limit reached",
                {"daily_loss": daily_loss},
            )
        drawdown = (
            max(Decimal(0), (state.peak_equity - state.equity) / state.peak_equity)
            if state.peak_equity > 0
            else Decimal(0)
        )
        if drawdown >= limits.maximum_drawdown_fraction:
            return self._monitored_breach(
                RiskRejectionReason.DRAWDOWN_LIMIT,
                "maximum drawdown reached",
                {"drawdown": drawdown},
            )
        for symbol, symbol_gross in gross_by_symbol.items():
            if gross and symbol_gross / gross > limits.maximum_inventory_concentration:
                return self._monitored_breach(
                    RiskRejectionReason.INVENTORY_CONCENTRATION_LIMIT,
                    "live instrument concentration exceeds its limit",
                    {"symbol": symbol, "concentration": symbol_gross / gross},
                )
        return RiskDecision(True)

    def _monitored_breach(
        self,
        reason: RiskRejectionReason,
        message: str,
        metrics: dict[str, Decimal | int | str],
    ) -> RiskDecision:
        logger.critical(
            "live risk limit breached",
            extra={
                "risk_event": {
                    "reason": reason.value,
                    "message": message,
                    "metrics": {key: str(value) for key, value in metrics.items()},
                }
            },
        )
        return RiskDecision(False, reason, message, metrics)

    def _check(
        self, order: ProposedOrder, state: RiskSnapshot
    ) -> tuple[RiskRejectionReason, str, dict[str, Decimal | int | str]] | None:
        limits = self.limits
        if self._kill_switch.active:
            return (
                RiskRejectionReason.KILL_SWITCH,
                self._kill_switch.reason or "kill switch active",
                {},
            )
        if state.market_timestamp_ns > state.now_ns:
            return (RiskRejectionReason.INVALID_ORDER, "market timestamp is in the future", {})
        age = state.now_ns - order.quote_timestamp_ns
        if age < 0:
            return (RiskRejectionReason.INVALID_ORDER, "quote timestamp is in the future", {})
        if age > limits.maximum_quote_age_ns:
            return (
                RiskRejectionReason.QUOTE_TOO_OLD,
                "proposed order was generated from an old quote",
                {"quote_age_ns": age},
            )
        market_age = state.now_ns - state.market_timestamp_ns
        if market_age > limits.maximum_market_data_staleness_ns:
            return (
                RiskRejectionReason.MARKET_DATA_STALE,
                "market data exceeds the configured staleness limit",
                {"market_age_ns": market_age},
            )
        if order.quantity > limits.maximum_order_quantity:
            return (
                RiskRejectionReason.ORDER_QUANTITY_LIMIT,
                "order quantity exceeds its limit",
                {"quantity": order.quantity, "limit": limits.maximum_order_quantity},
            )
        if order.notional > limits.maximum_order_notional:
            return (
                RiskRejectionReason.ORDER_NOTIONAL_LIMIT,
                "order notional exceeds its limit",
                {"notional": order.notional, "limit": limits.maximum_order_notional},
            )
        if len(state.open_orders) >= limits.maximum_outstanding_orders:
            return (
                RiskRejectionReason.OUTSTANDING_ORDER_LIMIT,
                "maximum outstanding order count reached",
                {"open_orders": len(state.open_orders)},
            )
        if len(self._submission_times) >= limits.maximum_submissions_per_window:
            return (
                RiskRejectionReason.SUBMISSION_RATE_LIMIT,
                "order submission rate limit reached",
                {"recent_submissions": len(self._submission_times)},
            )

        mark = state.marks.get(order.symbol)
        if mark is None or not mark.is_finite() or mark <= 0:
            return (
                RiskRejectionReason.MARKET_DATA_STALE,
                "risk mark is missing or invalid for the proposed instrument",
                {"symbol": order.symbol},
            )
        position = state.positions.get(order.symbol, Decimal(0))
        buy_open = sum(
            (item.remaining_quantity for item in state.open_orders
             if item.symbol == order.symbol and item.side is Side.BUY),
            Decimal(0),
        )
        sell_open = sum(
            (item.remaining_quantity for item in state.open_orders
             if item.symbol == order.symbol and item.side is Side.SELL),
            Decimal(0),
        )
        worst_long = position + buy_open + (order.quantity if order.side is Side.BUY else 0)
        worst_short = position - sell_open - (order.quantity if order.side is Side.SELL else 0)
        if (
            order.side is Side.BUY and worst_long > limits.maximum_absolute_inventory
        ) or (
            order.side is Side.SELL and worst_short < -limits.maximum_absolute_inventory
        ):
            return (
                RiskRejectionReason.POSITION_LIMIT,
                "order would worsen exposure beyond the absolute position limit",
                {"worst_long": worst_long, "worst_short": worst_short},
            )

        gross_by_symbol: dict[str, Decimal] = {}
        for symbol, quantity in state.positions.items():
            symbol_mark = state.marks.get(symbol)
            if symbol_mark is None or not symbol_mark.is_finite() or symbol_mark <= 0:
                if quantity != 0:
                    return (
                        RiskRejectionReason.MARKET_DATA_STALE,
                        "risk mark is missing for a held instrument",
                        {"symbol": symbol},
                    )
                continue
            gross_by_symbol[symbol] = abs(quantity * symbol_mark)
        for exposure in state.open_orders:
            gross_by_symbol[exposure.symbol] = (
                gross_by_symbol.get(exposure.symbol, Decimal(0)) + exposure.notional
            )
        gross_by_symbol[order.symbol] = (
            gross_by_symbol.get(order.symbol, Decimal(0)) + order.notional
        )
        projected_gross = sum(gross_by_symbol.values(), Decimal(0))
        if projected_gross > limits.maximum_gross_exposure:
            return (
                RiskRejectionReason.GROSS_EXPOSURE_LIMIT,
                "projected gross exposure exceeds its limit",
                {"gross_exposure": projected_gross, "limit": limits.maximum_gross_exposure},
            )
        concentration = gross_by_symbol[order.symbol] / projected_gross if projected_gross else Decimal(0)
        if concentration > limits.maximum_inventory_concentration:
            return (
                RiskRejectionReason.INVENTORY_CONCENTRATION_LIMIT,
                "projected instrument concentration exceeds its limit",
                {"concentration": concentration, "limit": limits.maximum_inventory_concentration},
            )

        daily_loss = max(Decimal(0), state.session_start_equity - state.equity)
        if daily_loss >= limits.maximum_daily_loss:
            return (
                RiskRejectionReason.DAILY_LOSS_LIMIT,
                "daily loss limit reached",
                {"daily_loss": daily_loss, "limit": limits.maximum_daily_loss},
            )
        drawdown = (
            max(Decimal(0), (state.peak_equity - state.equity) / state.peak_equity)
            if state.peak_equity > 0
            else Decimal(0)
        )
        if drawdown >= limits.maximum_drawdown_fraction:
            return (
                RiskRejectionReason.DRAWDOWN_LIMIT,
                "maximum drawdown reached",
                {"drawdown": drawdown, "limit": limits.maximum_drawdown_fraction},
            )
        return None

    def _prune(self, times: deque[int], now_ns: int) -> None:
        if now_ns < 0:
            raise ValueError("timestamp must be nonnegative")
        cutoff = now_ns - self.limits.rate_window_ns
        while times and times[0] <= cutoff:
            times.popleft()
