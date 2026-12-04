"""Deterministic order-book features and event-time volatility estimates."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import MAX_PREC, Decimal, DecimalException, localcontext
import math
import sys

from .market_data import BookSnapshot, MarketDataError


class OutOfOrderMarketData(MarketDataError):
    """Raised instead of silently rewinding the calculator's state."""


@dataclass(frozen=True, slots=True)
class MarketStateConfig:
    """Tunable horizons for discrete snapshot-based market features.

    Volatility is the EWMA standard deviation of log returns per book update;
    it is not annualized. Half-life is expressed in the timestamp's nanosecond
    unit. Order-flow imbalance and momentum horizons count snapshots.
    ``decimal_precision`` controls scoped Decimal arithmetic and defaults to
    Python's standard 28 significant digits.
    """

    momentum_lookback: int = 5
    order_flow_lookback: int = 5
    volatility_half_life_ns: int = 1_000_000_000
    shock_z_score: float = 3.0
    minimum_shock_observations: int = 2
    decimal_precision: int = 28

    def __post_init__(self) -> None:
        for name in (
            "momentum_lookback",
            "order_flow_lookback",
            "volatility_half_life_ns",
            "decimal_precision",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.momentum_lookback > sys.maxsize or self.order_flow_lookback > sys.maxsize:
            raise ValueError("snapshot lookbacks exceed the platform's deque capacity")
        if self.decimal_precision > MAX_PREC:
            raise ValueError("decimal_precision exceeds the Decimal implementation limit")
        if (
            isinstance(self.minimum_shock_observations, bool)
            or not isinstance(self.minimum_shock_observations, int)
            or self.minimum_shock_observations < 1
        ):
            raise ValueError("minimum_shock_observations must be a positive integer")
        if isinstance(self.shock_z_score, bool) or not isinstance(self.shock_z_score, (int, float)):
            raise ValueError("shock_z_score must be finite and positive")
        try:
            shock_z_score = float(self.shock_z_score)
        except OverflowError as exc:
            raise ValueError("shock_z_score must be finite and positive") from exc
        if not math.isfinite(shock_z_score) or shock_z_score <= 0:
            raise ValueError("shock_z_score must be finite and positive")
        object.__setattr__(self, "shock_z_score", shock_z_score)


@dataclass(frozen=True, slots=True)
class MarketState:
    timestamp_ns: int
    mid_price: Decimal
    microprice: Decimal
    order_book_imbalance: float
    order_flow_imbalance: float
    momentum: float
    ewma_volatility: float
    volatility_shock: bool
    momentum_observations: int = 0
    momentum_window: int = 5


class MarketStateCalculator:
    """Convert strictly ordered book snapshots into deterministic features.

    This mutable calculator is single-consumer and not thread-safe. Callers
    must serialize updates in exchange sequence order.
    """

    def __init__(self, config: MarketStateConfig | None = None) -> None:
        self.config = config or MarketStateConfig()
        self._previous: BookSnapshot | None = None
        self._previous_mid: Decimal | None = None
        self._previous_timestamp_ns: int | None = None
        self._previous_sequence: int | None = None
        self._mid_history: deque[Decimal] = deque(maxlen=self.config.momentum_lookback + 1)
        self._flow_history: deque[tuple[Decimal, Decimal]] = deque(
            maxlen=self.config.order_flow_lookback
        )
        self._variance: float | None = None
        self._return_observations = 0

    def update(self, snapshot: BookSnapshot) -> MarketState:
        if not isinstance(snapshot, BookSnapshot):
            raise TypeError("snapshot must be a BookSnapshot")
        self._check_order(snapshot)

        try:
            with localcontext() as context:
                context.prec = self.config.decimal_precision
                (
                    state,
                    next_mid_history,
                    next_flow_history,
                    next_variance,
                    next_return_observations,
                ) = self._calculate(snapshot)
        except DecimalException as exc:
            raise MarketDataError(
                "snapshot cannot be represented at the configured decimal precision"
            ) from exc

        # Commit rolling state only after every feature has been calculated.
        # A malformed or unrepresentable snapshot cannot partially advance it.
        self._flow_history = next_flow_history
        self._mid_history = next_mid_history
        self._variance = next_variance
        self._return_observations = next_return_observations
        self._previous = snapshot
        self._previous_mid = state.mid_price
        self._previous_timestamp_ns = snapshot.timestamp_ns
        if snapshot.sequence is not None:
            self._previous_sequence = snapshot.sequence
        return state

    def _calculate(
        self, snapshot: BookSnapshot
    ) -> tuple[
        MarketState,
        deque[Decimal],
        deque[tuple[Decimal, Decimal]],
        float | None,
        int,
    ]:
        best_bid = snapshot.bids[0]
        best_ask = snapshot.asks[0]
        bid_price, ask_price = best_bid.price, best_ask.price
        mid = (bid_price + ask_price) / Decimal(2)
        total_top_quantity = best_bid.quantity + best_ask.quantity
        bid_share = Decimal(best_bid.quantity) / Decimal(total_top_quantity)
        ask_share = Decimal(best_ask.quantity) / Decimal(total_top_quantity)
        microprice = (
            ask_price * bid_share + bid_price * ask_share
        )
        if not mid.is_finite() or mid <= 0 or not microprice.is_finite() or microprice <= 0:
            raise MarketDataError("mid-price or microprice is outside the supported range")
        book_imbalance = float(
            Decimal(best_bid.quantity - best_ask.quantity) / Decimal(total_top_quantity)
        )

        flow = self._top_of_book_flow(snapshot)
        next_flow_history = deque(self._flow_history, maxlen=self.config.order_flow_lookback)
        next_flow_history.append((flow, total_top_quantity))
        flow_denominator = sum(
            (depth for _, depth in next_flow_history), start=Decimal(0)
        )
        flow_imbalance = float(
            sum((value for value, _ in next_flow_history), start=Decimal(0))
            / flow_denominator
        )

        next_mid_history = deque(
            self._mid_history, maxlen=self.config.momentum_lookback + 1
        )
        next_mid_history.append(mid)
        momentum = self._momentum(next_mid_history)
        next_variance, next_return_observations, volatility_shock = self._update_volatility(
            mid, snapshot.timestamp_ns
        )
        volatility = math.sqrt(next_variance or 0.0)
        if not all(
            math.isfinite(value)
            for value in (book_imbalance, flow_imbalance, momentum, volatility)
        ):
            raise MarketDataError("market-state feature is outside the supported numeric range")

        state = MarketState(
            timestamp_ns=snapshot.timestamp_ns,
            mid_price=mid,
            microprice=microprice,
            order_book_imbalance=book_imbalance,
            order_flow_imbalance=flow_imbalance,
            momentum=momentum,
            ewma_volatility=volatility,
            volatility_shock=volatility_shock,
            momentum_observations=max(0, len(next_mid_history) - 1),
            momentum_window=self.config.momentum_lookback,
        )

        return (
            state,
            next_mid_history,
            next_flow_history,
            next_variance,
            next_return_observations,
        )

    def _check_order(self, snapshot: BookSnapshot) -> None:
        if self._previous_timestamp_ns is not None and snapshot.timestamp_ns <= self._previous_timestamp_ns:
            raise OutOfOrderMarketData("snapshot timestamp must increase strictly")
        if (
            snapshot.sequence is not None
            and self._previous_sequence is not None
            and snapshot.sequence <= self._previous_sequence
        ):
            raise OutOfOrderMarketData("snapshot sequence must increase strictly")

    def _top_of_book_flow(self, current: BookSnapshot) -> Decimal:
        previous = self._previous
        if previous is None:
            return Decimal(0)

        prev_bid, bid = previous.bids[0], current.bids[0]
        if bid.price > prev_bid.price:
            bid_flow = bid.quantity
        elif bid.price == prev_bid.price:
            bid_flow = bid.quantity - prev_bid.quantity
        else:
            bid_flow = -prev_bid.quantity

        prev_ask, ask = previous.asks[0], current.asks[0]
        if ask.price > prev_ask.price:
            ask_flow = prev_ask.quantity
        elif ask.price == prev_ask.price:
            ask_flow = prev_ask.quantity - ask.quantity
        else:
            ask_flow = -ask.quantity
        return bid_flow + ask_flow

    @staticmethod
    def _momentum(mid_history: deque[Decimal]) -> float:
        if len(mid_history) < 2:
            return 0.0
        oldest = mid_history[0]
        latest = mid_history[-1]
        return float(latest / oldest - Decimal(1))

    def _update_volatility(
        self, mid: Decimal, timestamp_ns: int
    ) -> tuple[float | None, int, bool]:
        previous_mid = self._previous_mid
        previous_timestamp = self._previous_timestamp_ns
        if previous_mid is None or previous_timestamp is None:
            return self._variance, self._return_observations, False

        # Taking logs before converting avoids underflow in ``mid / previous``
        # for valid Decimal prices with a wide exponent range.
        log_return = float(mid.ln() - previous_mid.ln())
        if not math.isfinite(log_return):
            raise MarketDataError("log return is outside the supported numeric range")
        elapsed_ns = timestamp_ns - previous_timestamp
        half_life_ns = self.config.volatility_half_life_ns
        if elapsed_ns // half_life_ns >= 1075:
            # The float EWMA weight is below the representable subnormal range.
            decay = 0.0
        else:
            decay = math.exp(-math.log(2.0) * elapsed_ns / half_life_ns)
        previous_variance = self._variance
        squared_return = log_return * log_return
        if not math.isfinite(squared_return):
            raise MarketDataError("squared log return is outside the supported numeric range")
        variance = squared_return if previous_variance is None else (
            decay * previous_variance + (1.0 - decay) * squared_return
        )
        observations = self._return_observations + 1

        if observations < self.config.minimum_shock_observations:
            return variance, observations, False
        baseline = math.sqrt(previous_variance or 0.0)
        shock = abs(log_return) > self.config.shock_z_score * baseline
        return variance, observations, shock
