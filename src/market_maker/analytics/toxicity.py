"""Past-only fill markout estimator for adaptive quote padding."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal

from market_maker.execution.models import FillNotice
from market_maker.risk.models import Side


@dataclass(frozen=True, slots=True)
class MarkoutObservation:
    execution_id: str
    side: Side
    signed_markout_fraction: Decimal
    adverse_fraction: Decimal


@dataclass(frozen=True, slots=True)
class ToxicitySnapshot:
    fraction_per_side: Decimal
    matured_markouts: tuple[MarkoutObservation, ...]
    pending_markouts: int


@dataclass(frozen=True, slots=True)
class ToxicityConfig:
    horizon_updates: int = 3
    ewma_alpha: Decimal = Decimal("0.25")
    maximum_fraction: Decimal = Decimal("0.02")
    maximum_pending_fills: int = 10_000
    observation_history_limit: int = 10_000

    def __post_init__(self) -> None:
        if isinstance(self.horizon_updates, bool) or not isinstance(self.horizon_updates, int) or self.horizon_updates < 1:
            raise ValueError("horizon_updates must be a positive integer")
        if not (self.ewma_alpha.is_finite() and Decimal(0) < self.ewma_alpha <= Decimal(1)):
            raise ValueError("ewma_alpha must be in (0, 1]")
        if not (self.maximum_fraction.is_finite() and Decimal(0) <= self.maximum_fraction < Decimal(1)):
            raise ValueError("maximum_fraction must be in [0, 1)")
        for name in ("maximum_pending_fills", "observation_history_limit"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


class ToxicityEstimator:
    """Estimate adverse selection only after a configured number of updates."""

    def __init__(self, config: ToxicityConfig | None = None) -> None:
        self.config = config or ToxicityConfig()
        self._pending: deque[tuple[FillNotice, int]] = deque()
        self._side_ewma = {Side.BUY: Decimal(0), Side.SELL: Decimal(0)}
        self._last_index = -1
        self._last_timestamp_ns = -1
        self._matured: deque[MarkoutObservation] = deque(
            maxlen=self.config.observation_history_limit
        )
        self._overflowed = False

    @property
    def fraction_per_side(self) -> Decimal:
        if self._overflowed:
            return self.config.maximum_fraction
        return min(
            self.config.maximum_fraction,
            max(self._side_ewma.values(), default=Decimal(0)),
        )

    def record_fill(self, fill: FillNotice, update_index: int) -> None:
        if update_index < self._last_index:
            raise ValueError("fill update index cannot move backwards")
        if len(self._pending) >= self.config.maximum_pending_fills:
            self._overflowed = True
            return
        self._pending.append((fill, update_index))

    def update_market(
        self, *, mid_price: Decimal, timestamp_ns: int, update_index: int
    ) -> ToxicitySnapshot:
        if not mid_price.is_finite() or mid_price <= 0:
            raise ValueError("mid_price must be finite and positive")
        if update_index <= self._last_index or timestamp_ns <= self._last_timestamp_ns:
            raise ValueError("toxicity updates must be strictly ordered")
        self._last_index = update_index
        self._last_timestamp_ns = timestamp_ns
        matured_now: list[MarkoutObservation] = []
        while self._pending and update_index - self._pending[0][1] >= self.config.horizon_updates:
            fill, _ = self._pending.popleft()
            signed_markout = fill.side.sign * (mid_price - fill.price) / fill.price
            adverse = max(Decimal(0), -signed_markout)
            self._side_ewma[fill.side] = (
                self.config.ewma_alpha * adverse
                + (Decimal(1) - self.config.ewma_alpha) * self._side_ewma[fill.side]
            )
            observation = MarkoutObservation(
                fill.execution_id, fill.side, signed_markout, adverse
            )
            matured_now.append(observation)
            self._matured.append(observation)
        return ToxicitySnapshot(
            self.fraction_per_side, tuple(matured_now), len(self._pending)
        )

    @property
    def observations(self) -> tuple[MarkoutObservation, ...]:
        return tuple(self._matured)

