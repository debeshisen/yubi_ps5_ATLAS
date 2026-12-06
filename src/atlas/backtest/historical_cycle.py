"""Point-in-time agent decision and proposal freezing for historical runs.

This module sees only bars eligible at the decision timestamp. It has no
reference to the execution-open store or historical execution adapter.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal, ROUND_FLOOR
from hashlib import sha256
import json
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from atlas.agents.orchestrator import AgentOrchestrator, ProposalReport
from atlas.backtest.accounting import BacktestLedger
from atlas.backtest.contracts import BacktestConfig
from atlas.compliance.engine import ComplianceDecision, ComplianceEngine
from atlas.compliance.rules import TurnoverEvent
from atlas.market_data.models import MarketObservation
from atlas.market_data.provider import MarketDataProvider
from atlas.market_data.bars import MarketBarProvider, OHLCBar
from atlas.models import ClientMandate, Instrument, Order, PortfolioSnapshot, Proposal


@dataclass(frozen=True)
class FrozenHistoricalOrder:
    order: Order
    proposal_id: str
    expected_snapshot_version: int
    decision_timestamp: datetime
    maximum_fill_quantity: int
    liquidity_average_volume: int | None
    liquidity_sessions: tuple[date, ...]
    decision_data_hashes: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class HistoricalDecision:
    status: str
    decision_timestamp: datetime
    decision_session: date
    snapshot: PortfolioSnapshot
    proposal_report: ProposalReport
    proposal: Proposal | None
    compliance: ComplianceDecision | None
    frozen_orders: tuple[FrozenHistoricalOrder, ...]
    market_observations: tuple[MarketObservation, ...]
    compliance_observations: tuple[MarketObservation, ...]
    availability_assumption_version: str
    reasons: tuple[str, ...] = ()


class _DecisionObservationProvider(MarketDataProvider):
    """Immutable scalar view of bars fetched once at the decision cut."""

    def __init__(self, rows: tuple[MarketObservation, ...], as_of: datetime):
        self._rows = rows
        self._as_of = as_of

    def observations(self, instrument_ids: Sequence[str], *, as_of: datetime) -> tuple[MarketObservation, ...]:
        if as_of != self._as_of:
            raise ValueError("historical decision provider cannot be queried at a different as_of")
        requested = set(instrument_ids)
        return tuple(row for row in self._rows if row.instrument_id in requested
                     and row.observed_at <= as_of and row.available_at is not None and row.available_at <= as_of)


def _digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _latest_by_instrument(rows: tuple[MarketObservation, ...]) -> tuple[MarketObservation, ...]:
    latest: dict[str, MarketObservation] = {}
    for row in sorted(rows, key=lambda item: (item.observed_at, item.instrument_id, item.source)):
        latest[row.instrument_id] = row
    return tuple(latest[key] for key in sorted(latest))


class HistoricalDecisionEngine:
    """Runs the existing six-agent orchestrator and pre-trade compliance."""

    def __init__(self, *, mandate: ClientMandate, instruments: Sequence[Instrument],
                 config: BacktestConfig, bar_provider: MarketBarProvider,
                 calendar_sessions_by_instrument: Mapping[str, Sequence[date]],
                 ledger: BacktestLedger, compliance: ComplianceEngine,
                 orchestrator: AgentOrchestrator | None = None,
                 liquidity_lookback_sessions: int = 20,
                 minimum_liquidity_sessions: int = 5,
                 maximum_volume_participation: Decimal = Decimal("0.05")):
        if not isinstance(liquidity_lookback_sessions, int) or isinstance(liquidity_lookback_sessions, bool) or liquidity_lookback_sessions <= 0:
            raise ValueError("liquidity_lookback_sessions must be a positive integer")
        if not isinstance(minimum_liquidity_sessions, int) or isinstance(minimum_liquidity_sessions, bool) or not 0 < minimum_liquidity_sessions <= liquidity_lookback_sessions:
            raise ValueError("minimum_liquidity_sessions must be within the lookback")
        if not isinstance(maximum_volume_participation, Decimal) or not maximum_volume_participation.is_finite() or not 0 < maximum_volume_participation <= 1:
            raise ValueError("maximum_volume_participation must be a Decimal in (0, 1]")
        self.mandate = mandate
        self.instruments = tuple(instruments)
        self.instrument_map = {item.instrument_id: item for item in self.instruments}
        if len(self.instrument_map) != len(self.instruments):
            raise ValueError("instrument IDs must be unique")
        if set(config.universe) - self.instrument_map.keys():
            raise ValueError("backtest universe contains an unknown configured instrument")
        self.config = config
        self.bar_provider = bar_provider
        self.calendars = {iid: tuple(sessions) for iid, sessions in calendar_sessions_by_instrument.items()}
        if any(tuple(sorted(set(sessions))) != sessions for sessions in self.calendars.values()):
            raise ValueError("instrument calendars must be strictly increasing and unique")
        if set(config.universe) - self.calendars.keys():
            raise ValueError("backtest universe lacks explicit instrument calendars")
        self.sessions = config.calendar_sessions
        self.ledger = ledger
        self.compliance = compliance
        self.orchestrator = orchestrator or AgentOrchestrator()
        self.liquidity_lookback = liquidity_lookback_sessions
        self.minimum_liquidity_sessions = minimum_liquidity_sessions
        self.participation = maximum_volume_participation
        self.exchange_timezone = ZoneInfo(config.exchange_timezone)

    def decide(self, *, as_of: datetime, turnover_history: Sequence[TurnoverEvent] = ()) -> HistoricalDecision:
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("decision as_of must be timezone-aware")
        local = as_of.astimezone(self.exchange_timezone)
        session = local.date()
        if session not in self.sessions:
            raise ValueError("decision date must belong to the supplied exchange calendar")
        decision_clock = self.config.decision_time.replace(tzinfo=None)
        if local.timetz().replace(tzinfo=None) < decision_clock:
            raise ValueError("historical decisions must occur at or after configured post-close decision time")
        trading_session = self.sessions.index(session)
        current = dict(self.ledger.holdings)
        requested_ids = tuple(sorted(set(self.config.universe) | set(current)))
        raw_bars = self.bar_provider.bars(requested_ids, as_of=as_of)
        if any(bar.observed_at > as_of or bar.available_at is None or bar.available_at > as_of
               or bar.session_date > session for bar in raw_bars):
            raise ValueError("bar provider violated the historical decision point-in-time data cut")
        observations = tuple(bar.to_observation() for bar in raw_bars)
        provider = _DecisionObservationProvider(observations, as_of)
        snapshot = PortfolioSnapshot(self.mandate.client_id, self.ledger.state_version,
                                     self.ledger.cash_paise, current, as_of)
        report = self.orchestrator.propose(self.mandate, snapshot, self.instruments, provider, as_of=as_of)
        base = report.proposed_orders.proposal
        compliance_rows = _latest_by_instrument(observations)
        if base is None or not base.orders:
            return HistoricalDecision("NO_ORDERS", as_of, session, snapshot, report, None, None, (),
                observations, compliance_rows, self.config.availability_assumption_version,
                report.proposed_orders.reasons)

        order_seed = [(order.instrument_id, order.side, order.quantity) for order in base.orders]
        proposal_id = _digest({"client_id": self.mandate.client_id, "version": snapshot.version,
                               "as_of": as_of.isoformat(), "orders": order_seed})[:32]
        fixed_orders = tuple(replace(order, order_id=_digest({"proposal_id": proposal_id, "index": index,
                                                              "instrument_id": order.instrument_id,
                                                              "side": order.side, "quantity": order.quantity})[:32])
                             for index, order in enumerate(base.orders))
        proposal = Proposal(self.mandate.client_id, snapshot.version, as_of, fixed_orders,
                            base.agent, base.rationale, proposal_id)
        result = self.compliance.evaluate(self.mandate, snapshot, proposal, self.instrument_map,
            compliance_rows, trading_session=trading_session, turnover_history=turnover_history)
        if not result.allowed:
            return HistoricalDecision("REJECTED", as_of, session, snapshot, report, proposal, result, (),
                observations, compliance_rows, self.config.availability_assumption_version,
                result.rejection_reasons)
        frozen = tuple(self._freeze_order(order, proposal_id, snapshot.version, as_of, session, raw_bars)
                       for order in fixed_orders)
        return HistoricalDecision("READY", as_of, session, snapshot, report, proposal, result, frozen,
                                  observations, compliance_rows,
                                  self.config.availability_assumption_version, ())

    def _freeze_order(self, order: Order, proposal_id: str, version: int, as_of: datetime,
                      decision_session: date, bars: Sequence[OHLCBar]) -> FrozenHistoricalOrder:
        eligible_by_session = {bar.session_date: bar for bar in bars if bar.instrument_id == order.instrument_id
                               and bar.observed_at <= as_of and bar.available_at is not None
                               and bar.available_at <= as_of}
        expected_prior_sessions = tuple(session for session in self.calendars[order.instrument_id]
                                        if session < decision_session)[-self.liquidity_lookback:]
        prior = [eligible_by_session[session] for session in expected_prior_sessions
                 if session in eligible_by_session]
        if len(prior) < self.minimum_liquidity_sessions:
            average_volume = None
            capacity = 0
            liquidity_sessions: tuple[date, ...] = tuple(bar.session_date for bar in prior)
        else:
            average_volume = sum(bar.volume for bar in prior) // len(prior)
            raw_capacity = int((Decimal(average_volume) * self.participation).to_integral_value(rounding=ROUND_FLOOR))
            lot = self.instrument_map[order.instrument_id].lot_size
            capacity = min(order.quantity, raw_capacity // lot * lot)
            liquidity_sessions = tuple(bar.session_date for bar in prior)
        raw_hashes = tuple(sorted({(bar.session_date.isoformat(), bar.raw_file_sha256)
                                   for bar in prior}))
        return FrozenHistoricalOrder(order, proposal_id, version, as_of, capacity, average_volume,
                                     liquidity_sessions, raw_hashes)
