"""Chronological multi-session historical simulation orchestration.

The runner composes existing point-in-time decisions, later-session execution,
the isolated integer-paise ledger, sourced corporate actions and realized-NAV
analytics. It never connects to Phase 5's authoritative repository.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo
from pathlib import Path

from atlas.agents.orchestrator import AgentOrchestrator
from atlas.backtest.accounting import (
    ActionCoverage, AccountingError, BacktestLedger, LedgerEvent, NAVResult,
    check_accounting_eligibility, corporate_action_id,
)
from atlas.backtest.analytics import BacktestAnalytics, BacktestAnalyticsConfig, BacktestAnalyticsResult
from atlas.backtest.artifacts import RunArtifactStore
from atlas.backtest.contracts import BacktestConfig, BacktestResult, BacktestRun
from atlas.backtest.historical_cycle import HistoricalDecision, HistoricalDecisionEngine
from atlas.backtest.historical_execution import (
    ExecutionOpenProvider, HistoricalExecutionAdapter, HistoricalExecutionResult,
    HistoricalOrderOutcome,
)
from atlas.compliance.engine import ComplianceEngine
from atlas.market_data.bars import MarketBarProvider
from atlas.market_data.corporate_actions import CorporateAction
from atlas.market_data.models import MarketObservation, ObservationKind
from atlas.models import Instrument
from atlas.backtest.readiness import HistoricalReadinessResult

DECISION_SCHEDULE_VERSION = "every-n-sessions-from-run-start-v1"
RUNNER_VERSION = "atlas-multisession-runner-v1"
DEFAULT_OPEN = time(9, 15, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def _canonical(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _canonical(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    raise TypeError(f"cannot serialize run artifact value of type {type(value).__name__}")


def _json_bytes(value) -> bytes:
    return json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha(value) -> str:
    return sha256(_json_bytes(value)).hexdigest()


def _aware(moment: datetime, name: str) -> None:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class HistoricalRunArtifact:
    """In-memory, canonical run record; ``to_json`` is byte-stable for pinned inputs."""

    run: BacktestRun
    result: BacktestResult
    manifest: Mapping[str, object]
    decisions: tuple[HistoricalDecision, ...]
    executions: tuple[HistoricalExecutionResult, ...]
    ledger_events: tuple[LedgerEvent, ...]
    analytics: BacktestAnalyticsResult | None
    corporate_action_ledger_sha256: str
    data_classification: str
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "manifest", MappingProxyType(dict(self.manifest)))
        object.__setattr__(self, "decisions", tuple(self.decisions))
        object.__setattr__(self, "executions", tuple(self.executions))
        object.__setattr__(self, "ledger_events", tuple(self.ledger_events))
        object.__setattr__(self, "reasons", tuple(self.reasons))

    def to_json(self) -> str:
        payload = {
            "artifact_schema_version": 1,
            "run": self.run, "result": self.result, "manifest": self.manifest,
            "decisions": self.decisions, "executions": self.executions,
            "ledger_events": self.ledger_events, "analytics": self.analytics,
            "corporate_action_ledger_sha256": self.corporate_action_ledger_sha256,
            "data_classification": self.data_classification, "reasons": self.reasons,
        }
        return _json_bytes(payload).decode("utf-8")

    @property
    def artifact_sha256(self) -> str:
        return sha256(self.to_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _ScheduledDecision:
    decision: HistoricalDecision
    execution_session: date


class HistoricalBacktestRunner:
    """Run a mandate through supplied sessions with strict event ordering.

    ``data_rights_confirmed`` is an explicit caller assertion. Historical bars
    are blocked before simulation unless both that assertion and input hashes
    are present. Synthetic fixtures can run without representing real results.
    """

    def __init__(self, *, run: BacktestRun, instruments: Sequence[Instrument],
                 bar_provider: MarketBarProvider,
                 calendar_sessions_by_instrument: Mapping[str, Sequence[date]],
                 execution_open_provider: ExecutionOpenProvider,
                 compliance: ComplianceEngine, actions: Sequence[CorporateAction] = (),
                 action_coverage: ActionCoverage = ActionCoverage(),
                 analytics_config: BacktestAnalyticsConfig,
                 benchmark_observations: Sequence[MarketObservation] = (),
                 external_cash_flows_paise: Mapping[date, int] | None = None,
                 data_rights_confirmed: bool = False,
                 strategy_version: str = "rule-based-agent-allocation-v1",
                 decision_schedule_version: str = DECISION_SCHEDULE_VERSION,
                 exchange_open_time: time = DEFAULT_OPEN,
                 orchestrator: AgentOrchestrator | None = None,
                 readiness: HistoricalReadinessResult | None = None,
                 artifact_store: RunArtifactStore | None = None,
                 liquidity_lookback_sessions: int = 20,
                 minimum_liquidity_sessions: int = 5,
                 maximum_volume_participation: Decimal = Decimal("0.05")) -> None:
        if not isinstance(run, BacktestRun):
            raise TypeError("run must be BacktestRun")
        self.run_spec = run
        self.config = run.config
        self.mandate = run.mandate
        self.instruments = tuple(instruments)
        self.instrument_map = {item.instrument_id: item for item in self.instruments}
        if len(self.instrument_map) != len(self.instruments):
            raise ValueError("instrument IDs must be unique")
        if set(self.config.universe) - self.instrument_map.keys():
            raise ValueError("run universe includes an unconfigured instrument")
        if not isinstance(action_coverage, ActionCoverage):
            raise TypeError("action_coverage must be ActionCoverage")
        self.actions = tuple(sorted((action for action in actions if any(
            self.config.start_session <= d <= self.config.end_session
            for d in (action.effective_date, action.record_date, action.payment_date) if d is not None)),
            key=lambda a: (a.effective_date, a.instrument_id, a.action_type, corporate_action_id(a))))
        ids = [corporate_action_id(action) for action in self.actions]
        keys = [(a.instrument_id, a.action_type, a.effective_date) for a in self.actions]
        if len(ids) != len(set(ids)) or len(keys) != len(set(keys)):
            raise ValueError("corporate action inputs contain duplicate event identities")
        self.action_coverage = action_coverage
        self.bar_provider = bar_provider
        self.execution_open_provider = execution_open_provider
        self.compliance = compliance
        self.analytics = BacktestAnalytics(analytics_config)
        self.benchmark_observations = tuple(benchmark_observations)
        if not isinstance(data_rights_confirmed, bool):
            raise TypeError("data_rights_confirmed must be bool")
        self.data_rights_confirmed = data_rights_confirmed
        if not strategy_version or not decision_schedule_version:
            raise ValueError("strategy and decision schedule versions must be non-empty")
        self.strategy_version = strategy_version
        self.schedule_version = decision_schedule_version
        if not isinstance(exchange_open_time, time) or exchange_open_time.tzinfo is None:
            raise ValueError("exchange_open_time must be timezone-aware")
        self.exchange_open_time = exchange_open_time
        self.orchestrator = orchestrator
        if readiness is not None and not isinstance(readiness, HistoricalReadinessResult):
            raise TypeError("readiness must be a HistoricalReadinessResult")
        if artifact_store is not None and not isinstance(artifact_store, RunArtifactStore):
            raise TypeError("artifact_store must be a RunArtifactStore")
        self.readiness = readiness
        default_store = Path(__file__).resolve().parents[3] / "data" / "backtest" / "runs"
        self.artifact_store = artifact_store or RunArtifactStore(default_store)
        self.liquidity_lookback_sessions = liquidity_lookback_sessions
        self.minimum_liquidity_sessions = minimum_liquidity_sessions
        self.maximum_volume_participation = maximum_volume_participation
        self.timezone = ZoneInfo(self.config.exchange_timezone)
        self.sessions = tuple(d for d in self.config.calendar_sessions
                              if self.config.start_session <= d <= self.config.end_session)
        if not self.sessions or self.sessions[0] != self.config.start_session or self.sessions[-1] != self.config.end_session:
            raise ValueError("run window must contain start and end exchange sessions")
        if not isinstance(external_cash_flows_paise, Mapping):
            raise TypeError("external_cash_flows_paise must map session dates to integer paise")
        flows = dict(external_cash_flows_paise or {})
        for session, amount in flows.items():
            if session not in self.sessions:
                raise ValueError("external cash-flow date must be inside the run calendar")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount == 0:
                raise ValueError("external cash flows must be non-zero integer paise")
        self.external_flows = MappingProxyType(flows)
        if not isinstance(calendar_sessions_by_instrument, Mapping):
            raise TypeError("calendar_sessions_by_instrument must be an explicit mapping")
        self.instrument_calendars = {iid: tuple(days) for iid, days in calendar_sessions_by_instrument.items()}
        if any(tuple(sorted(set(days))) != days for days in self.instrument_calendars.values()):
            raise ValueError("instrument calendars must be strictly increasing and unique")
        if set(self.config.universe) - self.instrument_calendars.keys():
            raise ValueError("run universe lacks explicit provider calendars")
        if any(not set(self.sessions).issubset(self.instrument_calendars[iid]) for iid in self.config.universe):
            raise ValueError("each universe instrument calendar must include every configured run session")

    def run(self, *, max_sessions: int | None = None) -> HistoricalRunArtifact:
        if max_sessions is not None and (isinstance(max_sessions, bool) or not isinstance(max_sessions, int) or max_sessions <= 0):
            raise ValueError("max_sessions must be a positive integer or None")
        run_sessions = self.sessions if max_sessions is None else self.sessions[:max_sessions]
        start = self.sessions[0]
        open_at_start = self._open_timestamp(start)
        ledger = BacktestLedger(self.run_spec.run_id, self.mandate.initial_investment_paise, funded_at=open_at_start)
        decisions: list[HistoricalDecision] = []
        executions: list[HistoricalExecutionResult] = []
        pending: list[_ScheduledDecision] = []
        reasons: list[str] = []
        analytics_result = None
        status = "COMPLETED"
        evaluated = 0

        preflight_as_of = self._decision_timestamp(self.sessions[-1])
        initial_bars = self.bar_provider.bars(self.config.universe, as_of=preflight_as_of,
                                               start_session=self.sessions[0], end_session=self.sessions[-1])
        data_classification = self._classification(initial_bars)
        if data_classification == "synthetic":
            reasons.append("synthetic fixture data classification; outputs are not actual Indian market performance")
        if data_classification in {"historical", "mixed"} and not self.data_rights_confirmed:
            reasons.append("historical data intended-use permission is unconfirmed; simulation blocked before market use")
            return self._artifact(ledger, decisions, executions, None, "BLOCKED", 0, reasons,
                                  data_classification)
        if data_classification in {"historical", "mixed"} and not self.config.data_hashes:
            reasons.append("historical data and manifest SHA-256 hashes are required for reproducible runs")
            return self._artifact(ledger, decisions, executions, None, "BLOCKED", 0, reasons,
                                  data_classification)
        if data_classification in {"historical", "mixed"}:
            if self.readiness is None:
                reasons.append("central historical-data readiness assessment is missing")
                return self._artifact(ledger, decisions, executions, None, "BLOCKED", 0, reasons,
                                      data_classification)
            if self.readiness.status == "BLOCKED":
                reasons.extend(self.readiness.reasons)
                return self._artifact(ledger, decisions, executions, None, "BLOCKED", 0, reasons,
                                      data_classification)
        if data_classification == "unavailable":
            reasons.append("no point-in-time market bars are available in the requested run window")

        engine = HistoricalDecisionEngine(
            mandate=self.mandate, instruments=self.instruments, config=self.config,
            bar_provider=self.bar_provider,
            calendar_sessions_by_instrument=self.instrument_calendars,
            ledger=ledger, compliance=self.compliance, orchestrator=self.orchestrator,
            liquidity_lookback_sessions=self.liquidity_lookback_sessions,
            minimum_liquidity_sessions=self.minimum_liquidity_sessions,
            maximum_volume_participation=self.maximum_volume_participation,
        )
        executor = HistoricalExecutionAdapter(
            mandate=self.mandate, instruments=self.instrument_map,
            calendar_sessions_by_instrument=self.instrument_calendars,
            execution_open_provider=self.execution_open_provider, ledger=ledger,
            compliance=self.compliance, exchange_timezone=self.config.exchange_timezone,
            exchange_open_time=self.exchange_open_time,
        )
        run_complete = True
        for index, session in enumerate(run_sessions):
            open_at = self._open_timestamp(session)
            try:
                if index > 0:
                    previous = run_sessions[index - 1]
                    late_previous = self._late_effective_actions(
                        previous, self._open_timestamp(previous), open_at, ledger)
                    if late_previous:
                        raise AccountingError("corporate actions became available after effective-session open; "
                                              "entitlement timing cannot be reconstructed safely: "
                                              + ", ".join(late_previous))
                    self._apply_actions(ledger, previous, open_at)
                    self._value(ledger, previous, open_at)
                self._apply_actions(ledger, session, open_at)
                if session in self.external_flows:
                    ledger.cash_flow(event_id=f"external-flow:{session.isoformat()}", session=session,
                        occurred_at=open_at, amount_paise=self.external_flows[session],
                        reason="scheduled external investor cash flow",
                        provenance={"run_id": self.run_spec.run_id, "schedule": "runner-input"})
                due_batches = [batch for batch in pending if batch.execution_session == session]
                pending = [batch for batch in pending if batch.execution_session != session]
                for batch in due_batches:
                    executions.append(executor.execute(batch.decision, execution_session=session))

                # The first run valuation is the first point-in-time eligible
                # session close. A separate same-date opening NAV would collide
                # with that close in the ledger's one-valuation-per-session key.

                decision_offset = self.sessions.index(session) - self.sessions.index(self.config.start_session)
                if decision_offset % self.config.rebalance_every_sessions == 0:
                    decision_time = self._decision_timestamp(session)
                    late = self._late_effective_actions(session, open_at, decision_time, ledger)
                    if late:
                        raise AccountingError("corporate actions became available after effective-session open; "
                                              "entitlement timing cannot be reconstructed safely: " + ", ".join(late))
                    decision = engine.decide(as_of=decision_time, turnover_history=executor.turnover_history)
                    decisions.append(decision)
                    if decision.status != "READY":
                        executions.append(executor.execute(decision))
                    else:
                        due_dates = self._order_due_sessions(decision)
                        if len(due_dates) != 1 or next(iter(due_dates), None) is None:
                            executions.append(self._unavailable_batch(decision,
                                "orders do not share a later eligible session within the configured calendars"))
                        elif next(iter(due_dates)) not in self.sessions:
                            executions.append(self._unavailable_batch(decision,
                                "no later eligible execution session exists inside the configured run window"))
                        else:
                            pending.append(_ScheduledDecision(decision, next(iter(due_dates))))
                evaluated += 1
            except AccountingError as exc:
                status = "BLOCKED"
                reasons.append(str(exc))
                run_complete = False
                break
            except (ValueError, KeyError) as exc:
                status = "BLOCKED"
                reasons.append(f"run input or point-in-time eligibility failure: {exc}")
                run_complete = False
                break
            except Exception as exc:  # Preserve an explicit failure artifact for interrupted runs.
                status = "FAILED"
                reasons.append(f"unexpected runner failure: {type(exc).__name__}: {exc}")
                run_complete = False
                break

        if max_sessions is not None and max_sessions < len(self.sessions) and run_complete:
            status = "INCOMPLETE"
            reasons.append(f"run interrupted after {len(run_sessions)} of {len(self.sessions)} configured sessions")
            run_complete = False

        if run_complete and len(run_sessions) == len(self.sessions):
            last = run_sessions[-1]
            last_time = self._decision_timestamp(last)
            try:
                late = self._late_effective_actions(last, self._open_timestamp(last), last_time, ledger)
                if late:
                    raise AccountingError("corporate actions became available after effective-session open; "
                                          "entitlement timing cannot be reconstructed safely: " + ", ".join(late))
                self._value(ledger, last, last_time)
            except (AccountingError, ValueError) as exc:
                status = "BLOCKED"
                reasons.append(str(exc))
                run_complete = False

            for batch in pending:
                executions.append(self._unavailable_batch(batch.decision,
                    "order has no later eligible execution session inside the run window"))
            pending.clear()

            if run_complete:
                try:
                    eligibility = self._eligibility(ledger, last_time)
                except (ValueError, KeyError, AccountingError) as exc:
                    eligibility = None
                    run_complete = False
                    status = "BLOCKED"
                    reasons.append(f"corporate-action eligibility check failed closed: {exc}")
                if eligibility is not None:
                    if eligibility.status != "ELIGIBLE":
                        reasons.extend(eligibility.reasons)
                    if not self.data_rights_confirmed and data_classification in {"historical", "mixed"}:
                        reasons.append("historical data use is not confirmed")
                    if data_classification in {"historical", "mixed"} and not self.config.data_hashes:
                        reasons.append("dataset/manifest hashes are missing")
                    eligible_for_metrics = (eligibility.status == "ELIGIBLE"
                        or (eligibility.status == "UNAVAILABLE" and self.readiness is not None
                            and not self.readiness.total_return_required
                            and self.readiness.status == "READY_WITH_RESTRICTIONS"))
                    eligible_for_metrics = (eligible_for_metrics
                        and (self.data_rights_confirmed or data_classification == "synthetic")
                        and bool(self.config.data_hashes))
                    analytics_eligibility = "ELIGIBLE" if eligibility.status == "ELIGIBLE" else eligibility.status
                    analytics_reasons = eligibility.reasons
                    try:
                        analytics_result = self.analytics.calculate(
                            ledger.valuations, ledger.events, calendar_sessions=self.sessions,
                            as_of=last_time, benchmark_observations=self.benchmark_observations,
                            total_return_eligibility=analytics_eligibility,
                            eligibility_reasons=analytics_reasons,
                        )
                    except (ValueError, KeyError, OverflowError) as exc:
                        status = "BLOCKED"
                        eligible_for_metrics = False
                        reasons.append(f"performance analytics inputs are unavailable: {exc}")
                    if not eligible_for_metrics:
                        reasons.append("complete historical performance is gated by data rights, source hashes and corporate-action eligibility")
                        status = "BLOCKED"
                    elif eligibility.status != "ELIGIBLE" and not (
                            self.readiness is not None and not self.readiness.total_return_required
                            and self.readiness.status == "READY_WITH_RESTRICTIONS"):
                        status = "BLOCKED"

        # Any scheduled batch left after a stop is explicitly incomplete; it is never
        # carried into an unrequested later session.
        for batch in pending:
            executions.append(self._unavailable_batch(batch.decision,
                "run ended before the order's scheduled execution session", status="INCOMPLETE"))

        return self._artifact(ledger, decisions, executions, analytics_result, status,
                              evaluated, reasons, data_classification)

    def _apply_actions(self, ledger: BacktestLedger, session: date, as_of: datetime) -> None:
        ledger.process_actions(self.actions, session=session, as_of=as_of)

    def _value(self, ledger: BacktestLedger, session: date, as_of: datetime) -> NAVResult:
        requested = tuple(sorted(set(self.config.universe) | set(ledger.holdings)))
        bars = self.bar_provider.bars(requested, as_of=as_of, start_session=session, end_session=session)
        return ledger.value(session=session, as_of=as_of, bars=bars)

    def _order_due_sessions(self, decision: HistoricalDecision) -> set[date | None]:
        due: set[date | None] = set()
        for frozen in decision.frozen_orders:
            calendar = self.instrument_calendars.get(frozen.order.instrument_id, ())
            date_after = decision.decision_timestamp.astimezone(self.timezone).date()
            due.add(next((d for d in calendar if d > date_after), None))
        return due

    @staticmethod
    def _unavailable_batch(decision: HistoricalDecision, reason: str,
                           status: str = "UNAVAILABLE") -> HistoricalExecutionResult:
        outcomes = tuple(HistoricalOrderOutcome(
            row.order.order_id, row.order.instrument_id, row.order.side,
            row.order.quantity, 0, row.order.quantity, status, reason,
        ) for row in decision.frozen_orders)
        return HistoricalExecutionResult(status, decision.proposal.proposal_id if decision.proposal else None,
            outcomes, None, decision.snapshot.version, (reason,))

    def _late_effective_actions(self, session: date, open_at: datetime, decision_at: datetime,
                                ledger: BacktestLedger) -> tuple[str, ...]:
        late: list[str] = []
        existing = {event.event_id for event in ledger.events}
        for action in self.actions:
            due = (action.record_date or action.effective_date) if action.action_type == "DIVIDEND" else action.effective_date
            if due != session or not open_at < action.available_at <= decision_at:
                continue
            stage = f"action:{corporate_action_id(action)}"
            entitlement = f"{stage}:entitlement"
            if action.action_type == "DIVIDEND":
                if entitlement in existing:
                    continue
            elif stage in existing:
                continue
            late.append(f"{action.action_type}:{action.instrument_id}:{action.effective_date.isoformat()}")
        return tuple(sorted(late))

    def _eligibility(self, ledger: BacktestLedger, as_of: datetime):
        ever_held: dict[str, int] = {}
        for valuation in ledger.valuations:
            for iid, quantity in valuation.positions.items():
                ever_held[iid] = max(ever_held.get(iid, 0), quantity)
        for iid, quantity in ledger.holdings.items():
            ever_held[iid] = max(ever_held.get(iid, 0), quantity)
        child_prices: set[str] = set()
        for action in self.actions:
            child = action.child_instrument_id
            if action.action_type != "DEMERGER" or not child or child not in self.instrument_map:
                continue
            expected = tuple(d for d in self.sessions if action.effective_date <= d < self.sessions[-1])
            if not expected:
                continue
            try:
                rows = self.bar_provider.bars((child,), as_of=as_of,
                    start_session=expected[0], end_session=expected[-1])
            except KeyError:
                rows = ()
            if set(row.session_date for row in rows if row.instrument_id == child) >= set(expected):
                child_prices.add(child)
        return check_accounting_eligibility(
            start_session=self.sessions[0], end_session=self.sessions[-1], positions=ever_held,
            actions=self.actions, coverage=self.action_coverage, as_of=as_of,
            require_complete_total_return=(self.readiness.total_return_required if self.readiness is not None else True),
            child_price_instruments=frozenset(child_prices),
        )

    def _artifact(self, ledger: BacktestLedger, decisions: Sequence[HistoricalDecision],
                  executions: Sequence[HistoricalExecutionResult], analytics: BacktestAnalyticsResult | None,
                  status: str, evaluated: int, reasons: Sequence[str], data_classification: str) -> HistoricalRunArtifact:
        cutoff_session = self.sessions[min(max(evaluated - 1, 0), len(self.sessions) - 1)]
        action_cutoff = self._decision_timestamp(cutoff_session)
        actions_payload = tuple({
            "instrument_id": a.instrument_id, "action_type": a.action_type,
            "effective_date": a.effective_date.isoformat(), "available_at": a.available_at.isoformat(),
            "ratio_new": a.ratio_new, "ratio_old": a.ratio_old,
            "cash_per_share_paise": a.cash_per_share_paise, "source_url": a.source_url,
            "source_note": a.source_note, "child_instrument_id": a.child_instrument_id,
            "record_date": a.record_date.isoformat() if a.record_date else None,
            "payment_date": a.payment_date.isoformat() if a.payment_date else None,
            "event_id": corporate_action_id(a),
        } for a in self.actions if a.available_at <= action_cutoff)
        action_hash = _sha(actions_payload)
        ledger_events = ledger.events
        ledger_hash = ledger_events[-1].event_hash if ledger_events else "0" * 64
        manifest = {
            "runner_version": RUNNER_VERSION,
            "configuration_version": "backtest-config-v1",
            "run_id": self.run_spec.run_id,
            "strategy_version": self.strategy_version,
            "decision_schedule_version": self.schedule_version,
            "decision_schedule": {"type": "every_n_sessions_from_start",
                "rebalance_every_sessions": self.config.rebalance_every_sessions,
                "decision_time": self.config.decision_time.isoformat()},
            "mandate": self.mandate,
            "initial_capital_paise": self.mandate.initial_investment_paise,
            "instruments": tuple(sorted(self.instruments, key=lambda item: item.instrument_id)),
            "config": self.config,
            "analytics_config": self.analytics.config,
            "configuration_sha256": _sha(self.config),
            "start_session": self.sessions[0], "end_session": self.sessions[-1],
            "calendar_sessions": self.sessions,
            "data_hashes": self.config.data_hashes,
            "benchmark_observations": self.benchmark_observations,
            "readiness": self.readiness,
            "corporate_action_ledger_sha256": action_hash,
            "corporate_actions": actions_payload,
            "action_coverage": self.action_coverage,
            "availability_assumption_version": self.config.availability_assumption_version,
            "data_rights_confirmed": self.data_rights_confirmed,
            "data_classification": data_classification,
            "external_cash_flows_paise": self.external_flows,
            "execution_assumptions": {"open_time": self.exchange_open_time.isoformat(),
                "cost_model_version": self.config.cost_model_version,
                "transaction_cost_bps": self.compliance.rules.cost_model.transaction_cost_bps,
                "slippage_bps": self.compliance.rules.cost_model.slippage_bps,
                "minimum_cost_paise": self.compliance.rules.cost_model.minimum_cost_paise,
                "liquidity_lookback_sessions": self.liquidity_lookback_sessions,
                "minimum_liquidity_sessions": self.minimum_liquidity_sessions,
                "maximum_volume_participation": self.maximum_volume_participation},
            "event_ledger_sha256": ledger_hash,
            "sessions_evaluated": evaluated,
            "status": status,
        }
        manifest_hash = _sha(manifest)
        metric_values = {} if analytics is None else {
            name: metric.value for name, metric in analytics.metrics.items()
        }
        artifact_hashes = {"manifest": manifest_hash, "event_ledger": ledger_hash,
                           "corporate_action_ledger": action_hash}
        artifact_hashes.update({f"dataset:{key}": value for key, value in self.config.data_hashes.items()})
        limitations = tuple(dict.fromkeys(reasons))
        result = BacktestResult(self.run_spec.run_id, status, evaluated, metric_values,
                                limitations, artifact_hashes)
        artifact = HistoricalRunArtifact(self.run_spec, result, manifest, tuple(decisions),
            tuple(executions), ledger_events, analytics, action_hash, data_classification,
            tuple(dict.fromkeys(reasons)))
        self.artifact_store.persist(artifact)
        return artifact

    @staticmethod
    def _classification(bars) -> str:
        kinds = {row.kind for row in bars}
        if kinds == {ObservationKind.SYNTHETIC}:
            return "synthetic"
        if kinds == {ObservationKind.HISTORICAL}:
            return "historical"
        if kinds == {ObservationKind.HISTORICAL, ObservationKind.SYNTHETIC}:
            return "mixed"
        return "unavailable"

    def _open_timestamp(self, session: date) -> datetime:
        return datetime.combine(session, self.exchange_open_time.replace(tzinfo=None), self.timezone)

    def _decision_timestamp(self, session: date) -> datetime:
        return datetime.combine(session, self.config.decision_time.replace(tzinfo=None), self.timezone)

