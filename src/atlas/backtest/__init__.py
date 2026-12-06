"""Typed historical contracts, accounting, execution, analytics and run engine."""

from atlas.backtest.contracts import BacktestConfig, BacktestResult, BacktestRun, BacktestStatus
from atlas.backtest.accounting import (
    ActionCoverage, AccountingError, BacktestLedger, EligibilityResult, LedgerEvent,
    NAVResult, check_accounting_eligibility, corporate_action_id, transaction_fee_paise,
)
from atlas.backtest.historical_cycle import (
    FrozenHistoricalOrder, HistoricalDecision, HistoricalDecisionEngine,
)
from atlas.backtest.historical_execution import (
    ExecutionOpen, ExecutionOpenProvider, HistoricalCycleOutcome, HistoricalExecutionAdapter,
    HistoricalExecutionResult, HistoricalOrderOutcome, InMemoryExecutionOpenProvider,
    run_historical_cycle,
)
from atlas.backtest.analytics import (
    BacktestAnalytics, BacktestAnalyticsConfig, BacktestAnalyticsResult,
    DailyPortfolioReturn, MetricResult,
)
from atlas.backtest.runner import HistoricalBacktestRunner, HistoricalRunArtifact
from atlas.backtest.artifacts import PersistedArtifact, RunArtifactStore
from atlas.backtest.audit import AuditFinding, BacktestAuditor, BacktestAuditReport
from atlas.backtest.readiness import HistoricalReadinessResult, ReadinessCheck, evaluate_historical_readiness

__all__ = [
    "BacktestConfig", "BacktestRun", "BacktestResult", "BacktestStatus",
    "ActionCoverage", "AccountingError", "BacktestLedger", "EligibilityResult",
    "LedgerEvent", "NAVResult", "check_accounting_eligibility", "corporate_action_id",
    "transaction_fee_paise",
    "FrozenHistoricalOrder", "HistoricalDecision", "HistoricalDecisionEngine",
    "ExecutionOpen", "ExecutionOpenProvider", "HistoricalExecutionAdapter",
    "HistoricalExecutionResult", "HistoricalOrderOutcome", "InMemoryExecutionOpenProvider",
    "HistoricalCycleOutcome", "run_historical_cycle",
    "BacktestAnalytics", "BacktestAnalyticsConfig", "BacktestAnalyticsResult",
    "DailyPortfolioReturn", "MetricResult",
    "HistoricalBacktestRunner", "HistoricalRunArtifact",
    "PersistedArtifact", "RunArtifactStore", "AuditFinding", "BacktestAuditor",
    "BacktestAuditReport", "HistoricalReadinessResult", "ReadinessCheck",
    "evaluate_historical_readiness",
]
