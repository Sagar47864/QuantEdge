"""Shared development defaults for the local market-making simulation."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from market_maker.analytics import ToxicityConfig
from market_maker.execution.agent import AgentConfig
from market_maker.execution.sim_exchange import SimulatedExchangeConfig
from market_maker.market.market_state import MarketStateConfig
from market_maker.risk.models import RiskLimits
from market_maker.strategy.quoting import QuoteStrategyConfig


@dataclass(frozen=True, slots=True)
class MarketMakerConfig:
    initial_cash: Decimal = Decimal("100000")
    market_state: MarketStateConfig = field(default_factory=MarketStateConfig)
    strategy: QuoteStrategyConfig = field(default_factory=QuoteStrategyConfig)
    risk: RiskLimits = field(default_factory=RiskLimits)
    exchange: SimulatedExchangeConfig = field(default_factory=SimulatedExchangeConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    toxicity: ToxicityConfig = field(default_factory=ToxicityConfig)

    def __post_init__(self) -> None:
        if not self.initial_cash.is_finite() or self.initial_cash <= 0:
            raise ValueError("initial_cash must be finite and positive")

