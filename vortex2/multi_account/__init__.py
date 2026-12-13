"""
vortex2.multi_account — Broker-Independent Multi-Account Platform (Shadow-Only)

Supports genuine MT5 read-only connectivity (OctaAdapter, VantageAdapter, MT5ReadOnlyAdapter)
and explicit unit-test mocks (MockBrokerAdapter, MockOctaAdapter, MockVantageAdapter) under
strict execution locks (HARD_DISARMED=True, SHADOW_ONLY=True, ORDER_EXECUTION_ENABLED=False,
LIVE_TRADING_ENABLED=False, STAGE2_PERMANENTLY_DISARMED=True).
"""

from vortex2.multi_account.broker_adapter import (
    BrokerAdapter,
    BrokerAccountSnapshot,
    BrokerPosition,
    BrokerSymbolSpec,
    BrokerTick,
    MT5ReadOnlyAdapter,
    MockBrokerAdapter,
    MockOctaAdapter,
    MockVantageAdapter,
    OctaAdapter,
    VantageAdapter,
    create_broker_adapter,
)
from vortex2.multi_account.account_management import (
    AccountHealthMonitor,
    AccountHealthStatus,
    AccountProfile,
    AccountStateSynchronizer,
    MultiAccountRegistry,
    ReconciliationResult,
)
from vortex2.multi_account.portfolio_risk import (
    COMBINED_REFERENCE_CAPITAL_USD,
    INITIAL_CAPITAL_USD,
    LIVE_STRATEGY_QUALIFICATION_STATUS,
    MAX_AGGREGATE_OPEN_RISK_USD,
    MAX_RISK_PER_TRADE_USD,
    MultiAccountPortfolioRiskManager,
    PortfolioRiskDecision,
    PortfolioRiskLedger,
    SwapEstimate,
    compute_swap_cost_usd,
)
from vortex2.multi_account.execution_lifecycle import (
    DuplicateOrderGuard,
    ExecutionAuditLogger,
    OrderIntent,
    OrderIntentManager,
    OrderIntentStage,
    ShadowExecutionSimulator,
)
from vortex2.multi_account.monitoring import (
    AlertEvent,
    AlertSeverity,
    GracefulRecoveryManager,
    ResourceWatchdog,
    UnifiedMonitor,
)

__all__ = [
    "AccountHealthMonitor",
    "AccountHealthStatus",
    "AccountProfile",
    "AccountStateSynchronizer",
    "AlertEvent",
    "AlertSeverity",
    "BrokerAccountSnapshot",
    "BrokerAdapter",
    "BrokerPosition",
    "BrokerSymbolSpec",
    "BrokerTick",
    "COMBINED_REFERENCE_CAPITAL_USD",
    "DuplicateOrderGuard",
    "ExecutionAuditLogger",
    "GracefulRecoveryManager",
    "INITIAL_CAPITAL_USD",
    "LIVE_STRATEGY_QUALIFICATION_STATUS",
    "MAX_AGGREGATE_OPEN_RISK_USD",
    "MAX_RISK_PER_TRADE_USD",
    "MT5ReadOnlyAdapter",
    "MockBrokerAdapter",
    "MockOctaAdapter",
    "MockVantageAdapter",
    "MultiAccountPortfolioRiskManager",
    "MultiAccountRegistry",
    "OctaAdapter",
    "OrderIntent",
    "OrderIntentManager",
    "OrderIntentStage",
    "PortfolioRiskDecision",
    "PortfolioRiskLedger",
    "ReconciliationResult",
    "ResourceWatchdog",
    "ShadowExecutionSimulator",
    "SwapEstimate",
    "UnifiedMonitor",
    "VantageAdapter",
    "compute_swap_cost_usd",
    "create_broker_adapter",
]
