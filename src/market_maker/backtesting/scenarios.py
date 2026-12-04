"""Seeded synthetic market regimes and adverse execution-flow scenarios."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
import random

from market_maker.execution.agent import MarketEvent
from market_maker.market.market_data import BookLevel, BookSnapshot
from market_maker.risk.models import Side


class ScenarioKind(StrEnum):
    LOW_VOLATILITY = "low_volatility"
    HIGH_VOLATILITY = "high_volatility"
    SUDDEN_JUMP = "sudden_jump"
    MOMENTUM_REVERSAL = "momentum_reversal"
    THIN_BOOK = "thin_book"
    DEPTH_IMBALANCE = "depth_imbalance"
    SPREAD_REGIME = "spread_regime"
    LIQUIDITY_WITHDRAWAL = "liquidity_withdrawal"
    REGIME_CHANGE = "regime_change"
    TOXIC_FLOW = "toxic_flow"
    INVENTORY_ACCUMULATION = "inventory_accumulation"
    PRICE_OSCILLATION = "price_oscillation"
    TRANSPORT_FAULTS = "transport_faults"


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    kind: ScenarioKind
    seed: int
    event_count: int = 200
    start_timestamp_ns: int = 1_000_000_000
    interval_ns: int = 1_000_000

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ScenarioKind):
            raise ValueError("kind must be a ScenarioKind")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        if isinstance(self.event_count, bool) or not isinstance(self.event_count, int) or self.event_count < 1:
            raise ValueError("event_count must be a positive integer")
        if self.start_timestamp_ns < 0 or self.interval_ns < 1:
            raise ValueError("scenario time values are invalid")


class ScenarioGenerator:
    """Create full snapshots from a seeded, deliberately limited toy market."""

    def __init__(self, spec: ScenarioSpec) -> None:
        self.spec = spec
        self.rng = random.Random(spec.seed)

    def generate(self) -> tuple[MarketEvent, ...]:
        events: list[MarketEvent] = []
        mid_ticks = 10_000
        for index in range(self.spec.event_count):
            mid_ticks = max(100, mid_ticks + self._price_delta(index))
            spread_ticks = self._spread_ticks(index)
            bid_ticks = mid_ticks - spread_ticks // 2
            ask_ticks = bid_ticks + spread_ticks
            bid_quantity, ask_quantity = self._depths(index)
            timestamp = self.spec.start_timestamp_ns + index * self.spec.interval_ns
            snapshot = BookSnapshot(
                timestamp_ns=timestamp,
                sequence=index,
                bids=(BookLevel(Decimal(bid_ticks).scaleb(-2), bid_quantity),),
                asks=(BookLevel(Decimal(ask_ticks).scaleb(-2), ask_quantity),),
            )
            aggressor = self._aggressor(index)
            mid = (snapshot.bids[0].price + snapshot.asks[0].price) / Decimal(2)
            half_spread = (snapshot.asks[0].price - snapshot.bids[0].price) / Decimal(2)
            excursion = max(half_spread * 2, Decimal("0.02"))
            trade_price = (
                mid + excursion if aggressor is Side.BUY
                else mid - excursion if aggressor is Side.SELL
                else mid
            )
            trade_quantity = (
                Decimal(self.rng.randint(1, 50)) / Decimal(10)
                if aggressor is not None
                else Decimal(0)
            )
            disconnect_at = self.spec.event_count // 3
            reconnect_at = disconnect_at + 5
            events.append(
                MarketEvent(
                    snapshot=snapshot,
                    aggressor=aggressor,
                    trade_price=trade_price,
                    trade_quantity=trade_quantity,
                    disconnect_before=(
                        self.spec.kind is ScenarioKind.TRANSPORT_FAULTS
                        and index == disconnect_at
                    ),
                    reconnect_before=(
                        self.spec.kind is ScenarioKind.TRANSPORT_FAULTS
                        and index == reconnect_at
                    ),
                )
            )
        return tuple(events)

    def _price_delta(self, index: int) -> int:
        kind = self.spec.kind
        if kind is ScenarioKind.LOW_VOLATILITY:
            return self.rng.choice((-1, 0, 0, 0, 1))
        if kind is ScenarioKind.HIGH_VOLATILITY:
            return self.rng.randint(-18, 18)
        if kind is ScenarioKind.SUDDEN_JUMP:
            if index == self.spec.event_count // 2:
                return self.rng.choice((-1, 1)) * 100
            return self.rng.randint(-2, 2)
        if kind is ScenarioKind.MOMENTUM_REVERSAL:
            return 3 if index < self.spec.event_count // 2 else -5
        if kind is ScenarioKind.REGIME_CHANGE:
            return self.rng.randint(-1, 1) if index < self.spec.event_count // 2 else self.rng.randint(-12, 12)
        if kind is ScenarioKind.PRICE_OSCILLATION:
            return 12 if index % 2 == 0 else -12
        if kind in {ScenarioKind.TOXIC_FLOW, ScenarioKind.INVENTORY_ACCUMULATION}:
            return -2 if kind is ScenarioKind.INVENTORY_ACCUMULATION else self.rng.randint(-4, 0)
        return self.rng.randint(-4, 4)

    def _spread_ticks(self, index: int) -> int:
        if self.spec.kind is ScenarioKind.SPREAD_REGIME:
            return self.rng.randint(2, 4) if index < self.spec.event_count // 2 else self.rng.randint(12, 30)
        if self.spec.kind is ScenarioKind.LIQUIDITY_WITHDRAWAL:
            return self.rng.randint(20, 60) if index % 25 == 12 else self.rng.randint(2, 8)
        if self.spec.kind is ScenarioKind.THIN_BOOK:
            return self.rng.randint(8, 25)
        if self.spec.kind in {ScenarioKind.HIGH_VOLATILITY, ScenarioKind.REGIME_CHANGE}:
            return self.rng.randint(4, 18)
        return self.rng.randint(2, 8)

    def _depths(self, index: int) -> tuple[int, int]:
        kind = self.spec.kind
        if kind in {ScenarioKind.THIN_BOOK, ScenarioKind.LIQUIDITY_WITHDRAWAL}:
            base = self.rng.randint(1, 4)
        else:
            base = self.rng.randint(5, 50)
        if kind is ScenarioKind.DEPTH_IMBALANCE:
            return (base * 20, base) if index % 2 == 0 else (base, base * 20)
        if kind is ScenarioKind.TOXIC_FLOW:
            return base, base * 8
        return base, self.rng.randint(1, 50) if kind is ScenarioKind.INVENTORY_ACCUMULATION else base

    def _aggressor(self, index: int) -> Side | None:
        kind = self.spec.kind
        if kind in {ScenarioKind.TOXIC_FLOW, ScenarioKind.INVENTORY_ACCUMULATION}:
            return Side.SELL
        if kind is ScenarioKind.PRICE_OSCILLATION:
            return Side.BUY if index % 2 == 0 else Side.SELL
        if kind is ScenarioKind.SUDDEN_JUMP and index == self.spec.event_count // 2:
            return Side.BUY if self.rng.random() < 0.5 else Side.SELL
        draw = self.rng.random()
        if draw < 0.15:
            return None
        return Side.BUY if draw < 0.575 else Side.SELL


def scenarios_for_phase(phase: str) -> tuple[ScenarioKind, ...]:
    if phase == "development":
        return (
            ScenarioKind.LOW_VOLATILITY,
            ScenarioKind.HIGH_VOLATILITY,
            ScenarioKind.MOMENTUM_REVERSAL,
            ScenarioKind.THIN_BOOK,
            ScenarioKind.TOXIC_FLOW,
            ScenarioKind.TRANSPORT_FAULTS,
        )
    if phase == "out_of_sample":
        return (
            ScenarioKind.SUDDEN_JUMP,
            ScenarioKind.DEPTH_IMBALANCE,
            ScenarioKind.SPREAD_REGIME,
            ScenarioKind.LIQUIDITY_WITHDRAWAL,
            ScenarioKind.REGIME_CHANGE,
            ScenarioKind.INVENTORY_ACCUMULATION,
            ScenarioKind.PRICE_OSCILLATION,
        )
    raise ValueError("phase must be development or out_of_sample")
