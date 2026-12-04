"""Sequential market-data-to-quote integration with mandatory risk gating."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import logging

from market_maker.analytics import ToxicityEstimator
from market_maker.execution.engine import ExecutionEngine
from market_maker.execution.models import (
    CancellationResult,
    ExchangeEvent,
    FillNotice,
    SubmissionResult,
)
from market_maker.market.market_data import BookSnapshot, MarketDataError
from market_maker.market.market_state import MarketState, MarketStateCalculator
from market_maker.risk.models import ProposedOrder, Side
from market_maker.strategy.models import ExposureState, InstrumentRules, QuoteRequest, TradingDecision
from market_maker.strategy.quoting import QuoteGenerator

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AgentConfig:
    symbol: str = "SYNTH-USD"
    instrument_rules: InstrumentRules = InstrumentRules(Decimal("0.01"), Decimal("0.1"))
    maker_fee_fraction: Decimal = Decimal("0.0002")

    def __post_init__(self) -> None:
        if not self.symbol or len(self.symbol) > 64:
            raise ValueError("symbol must contain 1 to 64 characters")
        if self.maker_fee_fraction < 0 or not self.maker_fee_fraction.is_finite():
            raise ValueError("maker_fee_fraction must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class MarketEvent:
    snapshot: BookSnapshot
    aggressor: Side | None = None
    trade_price: Decimal | None = None
    trade_quantity: Decimal = Decimal(0)
    processing_timestamp_ns: int | None = None
    disconnect_before: bool = False
    reconnect_before: bool = False

    def __post_init__(self) -> None:
        if self.aggressor is not None and not isinstance(self.aggressor, Side):
            raise ValueError("aggressor must be a Side or None")
        if not self.trade_quantity.is_finite() or self.trade_quantity < 0:
            raise ValueError("trade_quantity must be finite and nonnegative")
        if self.trade_price is not None and (
            not self.trade_price.is_finite() or self.trade_price <= 0
        ):
            raise ValueError("trade_price must be finite and positive")
        if self.processing_timestamp_ns is not None and (
            self.processing_timestamp_ns < self.snapshot.timestamp_ns
        ):
            raise ValueError("processing timestamp cannot precede the snapshot")
        if self.disconnect_before and self.reconnect_before:
            raise ValueError("one event cannot both disconnect and reconnect")

    @property
    def now_ns(self) -> int:
        return (
            self.snapshot.timestamp_ns
            if self.processing_timestamp_ns is None
            else self.processing_timestamp_ns
        )


@dataclass(frozen=True, slots=True)
class AgentStep:
    timestamp_ns: int
    market_state: MarketState | None
    decision: TradingDecision | None
    submissions: tuple[SubmissionResult, ...]
    cancellations: tuple[CancellationResult, ...]
    exchange_events: tuple[ExchangeEvent, ...]
    fills: tuple[FillNotice, ...]
    toxicity_fraction: Decimal
    stopped_reason: str | None = None


class MarketMakingAgent:
    """Single-consumer orchestration; all submissions pass the risk gate."""

    def __init__(
        self,
        *,
        market_state_calculator: MarketStateCalculator,
        quote_generator: QuoteGenerator,
        execution: ExecutionEngine,
        toxicity: ToxicityEstimator | None = None,
        config: AgentConfig | None = None,
    ) -> None:
        self.market_state_calculator = market_state_calculator
        self.quote_generator = quote_generator
        self.execution = execution
        self.toxicity = toxicity or ToxicityEstimator()
        self.config = config or AgentConfig()
        self._update_index = -1
        self._previous_half_spread: Decimal | None = None

    def on_market_event(self, event: MarketEvent) -> AgentStep:
        self._update_index += 1
        now_ns = event.now_ns
        snapshot = event.snapshot
        if event.disconnect_before and self.execution.connected:
            self.disconnect()
        if event.reconnect_before and not self.execution.connected:
            self.reconnect()
        try:
            market_state = self.market_state_calculator.update(snapshot)
        except (MarketDataError, ValueError) as exc:
            self.execution.activate_kill_switch(f"invalid market data: {exc}", now_ns)
            return AgentStep(now_ns, None, None, (), (), (), (), self.toxicity.fraction_per_side, str(exc))

        exchange_events = self.execution.process_market(
            snapshot,
            now_ns=now_ns,
            symbol=self.config.symbol,
            aggressor=event.aggressor,
            trade_price=event.trade_price,
            trade_quantity=event.trade_quantity,
        )
        mid = market_state.mid_price
        toxicity_snapshot = self.toxicity.update_market(
            mid_price=mid,
            timestamp_ns=snapshot.timestamp_ns,
            update_index=self._update_index,
        )
        fills = self.execution.take_new_fills()
        for fill in fills:
            self.toxicity.record_fill(fill, self._update_index)
        if self.execution.fill_notice_overflow:
            self.execution.activate_kill_switch(
                "execution fill analytics queue overflow", now_ns
            )

        if self.execution.risk.kill_switch.active:
            return AgentStep(
                now_ns,
                market_state,
                None,
                (),
                (),
                exchange_events,
                fills,
                toxicity_snapshot.fraction_per_side,
                self.execution.risk.kill_switch.reason,
            )
        if not self.execution.connected:
            return AgentStep(
                now_ns,
                market_state,
                None,
                (),
                (),
                exchange_events,
                fills,
                toxicity_snapshot.fraction_per_side,
                "exchange_disconnected",
            )

        inventory = self.execution.portfolio.positions.get(self.config.symbol, Decimal(0))
        bid_working = sum(
            (order.remaining_quantity for order in self.execution.active_orders
             if order.symbol == self.config.symbol and order.side is Side.BUY),
            Decimal(0),
        )
        ask_working = sum(
            (order.remaining_quantity for order in self.execution.active_orders
             if order.symbol == self.config.symbol and order.side is Side.SELL),
            Decimal(0),
        )
        decision = self.quote_generator.generate(
            QuoteRequest(
                snapshot=snapshot,
                market_state=market_state,
                exposure=ExposureState(inventory, bid_working, ask_working),
                instrument_rules=self.config.instrument_rules,
                fee_fraction_per_side=self.config.maker_fee_fraction,
                toxicity_fraction_per_side=toxicity_snapshot.fraction_per_side,
                previous_half_spread=self._previous_half_spread,
            )
        )
        self._previous_half_spread = decision.applied_half_spread or self._previous_half_spread
        if not decision.is_quoting:
            return AgentStep(
                now_ns,
                market_state,
                decision,
                (),
                (),
                exchange_events,
                fills,
                toxicity_snapshot.fraction_per_side,
                decision.no_quote_reason.value,
            )

        cancellations: list[CancellationResult] = []
        retained_sides: set[Side] = set()
        blocked_sides: set[Side] = set()
        target_quotes = {
            Side.BUY: (decision.bid_price, decision.bid_quantity),
            Side.SELL: (decision.ask_price, decision.ask_quantity),
        }
        active_orders = self.execution.active_orders
        for active in active_orders:
            target_price, target_quantity = target_quotes[active.side]
            if (
                target_price == active.price
                and target_quantity == active.remaining_quantity
                and active.side not in retained_sides
            ):
                retained_sides.add(active.side)
            else:
                cancel_result = self.execution.request_cancel(active.client_order_id, now_ns)
                cancellations.append(cancel_result)
                blocked_sides.add(active.side)

        submissions: list[SubmissionResult] = []
        for side, price, quantity in (
            (Side.BUY, decision.bid_price, decision.bid_quantity),
            (Side.SELL, decision.ask_price, decision.ask_quantity),
        ):
            if price is None or quantity <= 0 or side in retained_sides or side in blocked_sides:
                continue
            key = (
                f"{self.config.symbol}:{snapshot.timestamp_ns}:{side.value}:"
                f"{price}:{quantity}"
            )
            proposed = ProposedOrder(
                idempotency_key=key,
                symbol=self.config.symbol,
                side=side,
                price=price,
                quantity=quantity,
                quote_timestamp_ns=snapshot.timestamp_ns,
            )
            submissions.append(self.execution.submit(proposed, now_ns))
        return AgentStep(
            now_ns,
            market_state,
            decision,
            tuple(submissions),
            tuple(cancellations),
            exchange_events,
            fills,
            toxicity_snapshot.fraction_per_side,
        )

    def disconnect(self) -> None:
        self.execution.disconnect()

    def reconnect(self, now_ns: int | None = None):
        return self.execution.reconnect(now_ns)

