"""Order state, simulated exchange, and portfolio accounting."""

from .engine import ExecutionCounters, ExecutionEngine
from .models import (
    CancellationResult,
    ExchangeEvent,
    ExchangeEventType,
    FillNotice,
    OrderRecord,
    OrderState,
    ReconciliationResult,
    ReconciliationSnapshot,
    RemoteOrderSnapshot,
    SubmissionResult,
)
from .portfolio import Portfolio
from .sim_exchange import SimulatedExchange, SimulatedExchangeConfig

__all__ = [
    "CancellationResult",
    "ExchangeEvent",
    "ExchangeEventType",
    "FillNotice",
    "ExecutionCounters",
    "ExecutionEngine",
    "OrderRecord",
    "OrderState",
    "Portfolio",
    "ReconciliationResult",
    "ReconciliationSnapshot",
    "RemoteOrderSnapshot",
    "SimulatedExchange",
    "SimulatedExchangeConfig",
    "SubmissionResult",
]


def __getattr__(name: str):
    if name in {"AgentConfig", "AgentStep", "MarketEvent", "MarketMakingAgent"}:
        from . import agent

        return getattr(agent, name)
    raise AttributeError(name)
