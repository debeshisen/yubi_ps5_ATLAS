"""Later-session open execution for immutable, already-approved orders.

Only this adapter can read execution-session opens. The agent decision engine
does not receive this source or any execution-session OHLC/volume fields.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Iterable, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo

from atlas.backtest.accounting import BacktestLedger
from atlas.backtest.historical_cycle import FrozenHistoricalOrder, HistoricalDecision, HistoricalDecisionEngine
from atlas.compliance.engine import ComplianceDecision, ComplianceEngine
from atlas.compliance.rules import TurnoverEvent
from atlas.execution.broker import BrokerSimulator
from atlas.market_data.bars import InMemoryMarketBarProvider, OHLCBar
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import ClientMandate, Instrument, PortfolioSnapshot, Proposal


@dataclass(frozen=True)
class ExecutionOpen:
    instrument_id: str
    session_date: date
    open_paise: int
    source: str
    raw_file_sha256: str
    bar_available_at: datetime
    kind: ObservationKind


class ExecutionOpenProvider(Protocol):
    def open_for(self, order: FrozenHistoricalOrder, execution_session: date) -> ExecutionOpen | None: ...


class InMemoryExecutionOpenProvider:
    """Validated source which returns only the open and lineage for a frozen order."""

    def __init__(self, bars: Iterable[OHLCBar], instruments: Mapping[str, Instrument],
                 calendar_sessions_by_instrument: Mapping[str, Sequence[date]], *,
                 exchange_timezone: str = "Asia/Kolkata"):
        self._provider = InMemoryMarketBarProvider(
            bars, instruments, calendar_sessions_by_instrument,
            exchange_timezone=ZoneInfo(exchange_timezone),
        )
        self._bars = {(bar.instrument_id, bar.session_date): bar for bar in self._provider._bars}
        self._calendars = {iid: frozenset(sessions) for iid, sessions in calendar_sessions_by_instrument.items()}
        self._timezone = ZoneInfo(exchange_timezone)

    def open_for(self, order: FrozenHistoricalOrder, execution_session: date) -> ExecutionOpen | None:
        if not order.order.order_id:
            raise ValueError("execution open lookup requires a frozen order ID")
        if execution_session <= order.decision_timestamp.astimezone(self._timezone).date():
            raise ValueError("same-session or earlier execution is prohibited")
        iid = order.order.instrument_id
        if execution_session not in self._calendars.get(iid, ()):
            return None
        bar = self._bars.get((iid, execution_session))
        if bar is None or bar.available_at is None:
            return None
        return ExecutionOpen(iid, execution_session, bar.open_paise, bar.source,
                             bar.raw_file_sha256, bar.available_at, bar.kind)


@dataclass(frozen=True)
class HistoricalOrderOutcome:
    order_id: str
    instrument_id: str
    side: str
    requested_quantity: int
    filled_quantity: int
    unfilled_quantity: int
    status: str
    reason: str
    execution_session: date | None = None
    execution_timestamp: datetime | None = None
    reference_open_paise: int | None = None
    execution_price_paise: int | None = None
    gross_notional_paise: int = 0
    fee_paise: int = 0
    slippage_paise: int = 0
    ledger_event_id: str | None = None
    source: str | None = None
    raw_file_sha256: str | None = None
    bar_available_at: datetime | None = None


@dataclass(frozen=True)
class HistoricalExecutionResult:
    status: str
    proposal_id: str | None
    outcomes: tuple[HistoricalOrderOutcome, ...]
    post_trade_compliance: ComplianceDecision | None
    resulting_snapshot_version: int
    reasons: tuple[str, ...] = ()
    replayed_idempotently: bool = False


@dataclass(frozen=True)
class HistoricalCycleOutcome:
    decision: HistoricalDecision
    execution: HistoricalExecutionResult


def run_historical_cycle(decision_engine: HistoricalDecisionEngine,
                         execution_adapter: "HistoricalExecutionAdapter", *,
                         as_of: datetime) -> HistoricalCycleOutcome:
    """Run one decision, then submit only its already-frozen orders to execution."""
    decision = decision_engine.decide(as_of=as_of, turnover_history=execution_adapter.turnover_history)
    return HistoricalCycleOutcome(decision, execution_adapter.execute(decision))


class HistoricalExecutionAdapter:
    """Fills approved frozen orders at the first explicit later-session open."""

    def __init__(self, *, mandate: ClientMandate, instruments: Mapping[str, Instrument],
                 calendar_sessions_by_instrument: Mapping[str, Sequence[date]],
                 execution_open_provider: ExecutionOpenProvider, ledger: BacktestLedger,
                 compliance: ComplianceEngine, exchange_timezone: str = "Asia/Kolkata",
                 exchange_open_time: time = time(9, 15, tzinfo=timezone(timedelta(hours=5, minutes=30)))):
        if exchange_open_time.tzinfo is None:
            raise ValueError("exchange_open_time must be timezone-aware")
        self.mandate = mandate
        self.instruments = dict(instruments)
        self.calendars = {iid: tuple(sessions) for iid, sessions in calendar_sessions_by_instrument.items()}
        self.source = execution_open_provider
        self.ledger = ledger
        self.compliance = compliance
        self.timezone = ZoneInfo(exchange_timezone)
        self.open_time = exchange_open_time
        self._cache: dict[str, HistoricalExecutionResult] = {}
        self._turnover: list[TurnoverEvent] = []

    @property
    def turnover_history(self) -> tuple[TurnoverEvent, ...]:
        return tuple(self._turnover)

    def execute(self, decision: HistoricalDecision, *, execution_session: date | None = None) -> HistoricalExecutionResult:
        if decision.status == "NO_ORDERS":
            return HistoricalExecutionResult("NO_ORDERS", None, (), None,
                                               self.ledger.state_version, decision.reasons)
        if decision.status != "READY" or decision.proposal is None or decision.compliance is None:
            return HistoricalExecutionResult("REJECTED", decision.proposal.proposal_id if decision.proposal else None,
                (), decision.compliance, self.ledger.state_version,
                decision.reasons or ("decision did not pass pre-trade compliance",))
        proposal_id = decision.proposal.proposal_id
        if proposal_id in self._cache:
            return replace(self._cache[proposal_id], replayed_idempotently=True)
        expected_version = decision.snapshot.version
        if self.ledger.state_version != expected_version:
            return self._rejected(decision, "snapshot version conflict before historical execution")

        chosen_sessions: dict[str, date] = {}
        decision_date = decision.decision_timestamp.astimezone(self.timezone).date()
        for item in decision.frozen_orders:
            calendar = self.calendars.get(item.order.instrument_id, ())
            eligible = next((day for day in calendar if day > decision_date), None)
            if eligible is None:
                chosen_sessions[item.order.instrument_id] = date.max
            else:
                chosen_sessions[item.order.instrument_id] = eligible
        if execution_session is not None:
            if execution_session <= decision_date:
                raise ValueError("same-session execution is prohibited; orders require a later eligible session")
            expected = set(chosen_sessions.values())
            if expected != {execution_session}:
                raise ValueError("execution_session must be the first explicit eligible session for every order")

        tentative: list[tuple[FrozenHistoricalOrder, object, ExecutionOpen, datetime]] = []
        outcomes: list[HistoricalOrderOutcome] = []
        for frozen in decision.frozen_orders:
            order = frozen.order
            target_session = chosen_sessions[order.instrument_id]
            if target_session == date.max:
                outcomes.append(self._outcome(frozen, "UNAVAILABLE", "no later exchange session in supplied calendar"))
                continue
            if target_session <= decision_date:
                raise ValueError("same-session execution is prohibited")
            execution_time = datetime.combine(target_session, self.open_time.replace(tzinfo=None), self.timezone)
            if execution_time <= decision.decision_timestamp:
                raise ValueError("execution open must be strictly later than decision timestamp")
            if frozen.maximum_fill_quantity < self.instruments[order.instrument_id].lot_size:
                outcomes.append(self._outcome(frozen, "UNAVAILABLE",
                    "insufficient previously available liquidity history or capacity for one lot", target_session))
                continue
            # This is the first access to the execution-session open. Orders and
            # quantities were already frozen by the decision engine.
            opened = self.source.open_for(frozen, target_session)
            if opened is None:
                outcomes.append(self._outcome(frozen, "UNAVAILABLE",
                    "execution-session open is missing or its availability is unknown", target_session))
                continue
            one_order_proposal = replace(decision.proposal, orders=(order,))
            broker = BrokerSimulator(self.instruments, self.compliance.rules.cost_model,
                max_fill_quantities={order.order_id: frozen.maximum_fill_quantity})
            broker_result = broker.simulate(one_order_proposal, {order.instrument_id: opened.open_paise}, {0: order.order_id})[0]
            if broker_result.fill is None:
                outcomes.append(self._outcome(frozen, "REJECTED", broker_result.reason, target_session,
                    opened=opened, execution_time=execution_time))
                continue
            tentative.append((frozen, broker_result.fill, opened, execution_time))
            outcomes.append(HistoricalOrderOutcome(order.order_id, order.instrument_id, order.side,
                order.quantity, broker_result.filled_quantity, broker_result.unfilled_quantity,
                broker_result.status, broker_result.reason, target_session, execution_time,
                opened.open_paise, broker_result.fill.execution_price_paise,
                broker_result.fill.gross_notional_paise, broker_result.fill.fee_paise,
                broker_result.fill.slippage_paise, f"fill:{order.order_id}", opened.source,
                opened.raw_file_sha256, opened.bar_available_at))

        if not tentative:
            status = "REJECTED" if outcomes and all(item.status == "REJECTED" for item in outcomes) else "UNAVAILABLE"
            result = HistoricalExecutionResult(status, proposal_id, tuple(outcomes), None,
                                               self.ledger.state_version,
                                               tuple(item.reason for item in outcomes if item.reason))
            self._cache[proposal_id] = result
            return result

        preview = BacktestLedger.replay(self.ledger.run_id, self.ledger.events)
        added_turnover: list[TurnoverEvent] = []
        opened_by_id: dict[str, ExecutionOpen] = {}
        execution_by_id: dict[str, datetime] = {}
        for frozen, fill, opened, execution_time in tentative:
            order = frozen.order
            preview.trade(event_id=f"fill:{order.order_id}", session=opened.session_date,
                occurred_at=execution_time, instrument_id=order.instrument_id, side=order.side,
                quantity=fill.quantity, price_paise=fill.execution_price_paise,
                reference_price_paise=fill.reference_price_paise, fee_paise=fill.fee_paise,
                slippage_paise=fill.slippage_paise,
                provenance={"proposal_id": proposal_id, "order_id": order.order_id,
                            "source": opened.source, "raw_file_sha256": opened.raw_file_sha256,
                            "bar_available_at": opened.bar_available_at.isoformat(),
                            "fill_proxy": "daily_bar_open"})
            index = self.calendars[order.instrument_id].index(opened.session_date)
            added_turnover.append(TurnoverEvent(index, fill.gross_notional_paise))
            opened_by_id[order.instrument_id] = opened
            execution_by_id[order.instrument_id] = execution_time

        fill_timestamp = max(execution_by_id.values())
        post_snapshot = PortfolioSnapshot(self.mandate.client_id, preview.state_version,
            preview.cash_paise, dict(preview.holdings), fill_timestamp)
        post_observations = {row.instrument_id: row for row in decision.compliance_observations}
        for iid, opened in opened_by_id.items():
            fill = next(fill for frozen, fill, op, _ in tentative if op.instrument_id == iid)
            timestamp = execution_by_id[iid]
            fill_kind = opened.kind
            fill_quality = QualityFlag.SYNTHETIC if fill_kind is ObservationKind.SYNTHETIC else QualityFlag.VERIFIED
            post_observations[iid] = MarketObservation(iid, timestamp, timestamp,
                fill.execution_price_paise, "INR", "paise_per_unit", "historical.execution.open",
                fill_kind,
                {"session_date": opened.session_date.isoformat(), "open_paise": str(opened.open_paise),
                 "raw_file_sha256": opened.raw_file_sha256, "bar_source": opened.source,
                 "bar_available_at": opened.bar_available_at.isoformat(), "fill_proxy": "daily_bar_open"},
                frozenset({fill_quality}))
        turnover_session = max(self.calendars[iid].index(opened.session_date)
                               for iid, opened in opened_by_id.items())
        post_check = self.compliance.validate_post_trade(self.mandate, post_snapshot, self.instruments,
            tuple(post_observations[key] for key in sorted(post_observations)), as_of=fill_timestamp,
            trading_session=turnover_session, turnover_history=tuple(self._turnover + added_turnover))
        if not post_check.allowed:
            rejected = tuple(replace(item, filled_quantity=0, unfilled_quantity=item.requested_quantity,
                status="REJECTED", reason="post-fill compliance rejected tentative batch: "
                + "; ".join(post_check.rejection_reasons), gross_notional_paise=0,
                fee_paise=0, slippage_paise=0, ledger_event_id=None)
                if item.order_id in {frozen.order.order_id for frozen, *_ in tentative} else item
                for item in outcomes)
            result = HistoricalExecutionResult("REJECTED", proposal_id, rejected, post_check,
                self.ledger.state_version, post_check.rejection_reasons)
            self._cache[proposal_id] = result
            return result

        for frozen, fill, opened, execution_time in tentative:
            order = frozen.order
            self.ledger.trade(event_id=f"fill:{order.order_id}", session=opened.session_date,
                occurred_at=execution_time, instrument_id=order.instrument_id, side=order.side,
                quantity=fill.quantity, price_paise=fill.execution_price_paise,
                reference_price_paise=fill.reference_price_paise, fee_paise=fill.fee_paise,
                slippage_paise=fill.slippage_paise,
                provenance={"proposal_id": proposal_id, "order_id": order.order_id,
                            "source": opened.source, "raw_file_sha256": opened.raw_file_sha256,
                            "bar_available_at": opened.bar_available_at.isoformat(),
                            "fill_proxy": "daily_bar_open"})
            self._turnover.append(TurnoverEvent(self.calendars[order.instrument_id].index(opened.session_date),
                                                fill.gross_notional_paise))
        filled_ids = {frozen.order.order_id for frozen, *_ in tentative}
        adjusted_outcomes = tuple(replace(item, ledger_event_id=f"fill:{item.order_id}")
                                  if item.order_id in filled_ids else item for item in outcomes)
        has_partial = any(item.status == "PARTIAL" for item in adjusted_outcomes)
        has_unavailable = any(item.status == "UNAVAILABLE" for item in adjusted_outcomes)
        status = "PARTIAL" if has_partial or has_unavailable else "FILLED"
        result = HistoricalExecutionResult(status, proposal_id, adjusted_outcomes, post_check,
            self.ledger.state_version, tuple(item.reason for item in adjusted_outcomes if item.reason))
        self._cache[proposal_id] = result
        return result

    def _outcome(self, frozen: FrozenHistoricalOrder, status: str, reason: str,
                 session: date | None = None, *, opened: ExecutionOpen | None = None,
                 execution_time: datetime | None = None) -> HistoricalOrderOutcome:
        order = frozen.order
        return HistoricalOrderOutcome(order.order_id, order.instrument_id, order.side,
            order.quantity, 0, order.quantity, status, reason, session, execution_time,
            opened.open_paise if opened else None, None, 0, 0, 0, None,
            opened.source if opened else None, opened.raw_file_sha256 if opened else None,
            opened.bar_available_at if opened else None)

    def _rejected(self, decision: HistoricalDecision, reason: str) -> HistoricalExecutionResult:
        outcomes = tuple(self._outcome(order, "REJECTED", reason) for order in decision.frozen_orders)
        return HistoricalExecutionResult("CONFLICT", decision.proposal.proposal_id if decision.proposal else None,
            outcomes, None, self.ledger.state_version, (reason,))
