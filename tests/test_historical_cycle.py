from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest

from atlas.agents.orchestrator import AgentOrchestrator
from atlas.agents.rebalancer import RebalanceProposal
from atlas.backtest.accounting import BacktestLedger
from atlas.backtest.contracts import BacktestConfig
from atlas.backtest.historical_cycle import HistoricalDecisionEngine
from atlas.backtest.historical_execution import (
    HistoricalExecutionAdapter, InMemoryExecutionOpenProvider, run_historical_cycle,
)
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.market_data.bars import InMemoryMarketBarProvider, OHLCBar
from atlas.models import ClientMandate, Instrument, Order, Proposal

IST = ZoneInfo("Asia/Kolkata")
D0, D1, D2, D3, D4 = (date(2026, 12, day) for day in (1, 2, 3, 4, 7))
IDS = ("NSEEQ:ALPHA", "NSEEQ:GOVT")


def stamp(day, hour=16, minute=0):
    return datetime.combine(day, time(hour, minute), IST)


def setup(*, volume=1_000, include_govt=True, unknown_availability=False,
          unknown_execution_availability=False, instrument_restricted=False,
          orchestrator=None, execution_days=(D0, D1, D2, D3)):
    equity = Instrument(IDS[0], "EQUITY", "INR", 1, "liquid", "Alpha Ltd", "alpha", "fixture", "paise_per_unit")
    govt = Instrument(IDS[1], "GOVERNMENT_SECURITY", "INR", 1, "liquid", "Government of India", "bonds", "fixture", "paise_per_unit")
    instruments = (equity, govt) if include_govt else (equity,)
    ids = frozenset(item.instrument_id for item in instruments)
    restricted = frozenset({IDS[0]}) if instrument_restricted else frozenset()
    permitted = ids - restricted
    mandate = ClientMandate("BACKTEST-CLIENT", 1_000_000, "long-term growth", "Moderate", 365,
        10_000, Decimal("0.60"), Decimal("0"), Decimal("0.70"), permitted, restricted,
        Decimal("1.0"), 21)
    dates = (D0, D1, D2, D3)
    rows = []
    for iid in ids:
        for day in dates:
            close = 10_000
            opening = 11_000 if day == D3 and iid == IDS[0] else 10_500 if day == D3 else close
            availability_date = {D0: D1, D1: D2, D2: D3, D3: D4}[day]
            available = stamp(availability_date, 9, 15)
            if unknown_availability and iid == IDS[0] and day == D1:
                available = None
            if unknown_execution_availability and iid == IDS[0] and day == D3:
                available = None
            rows.append(OHLCBar(iid, day, opening, max(opening, close) + 200,
                min(opening, close) - 200, close, volume, 10, volume // 2,
                stamp(day, 15, 30), available, "INR", "paise_per_unit", "fixture.nse.eod",
                {"price_adjustment_status": "unadjusted", "fixture_session": day.isoformat()},
                sha256(f"{iid}|{day.isoformat()}".encode()).hexdigest()))
    calendars = {iid: execution_days for iid in ids}
    bar_provider = InMemoryMarketBarProvider(rows, {item.instrument_id: item for item in instruments}, calendars)
    execution_source = InMemoryExecutionOpenProvider(rows, {item.instrument_id: item for item in instruments}, calendars)
    config = BacktestConfig(D0, D4, tuple(sorted(ids)), (D0, D1, D2, D3, D4))
    ledger = BacktestLedger("run-historical", 1_000_000, funded_at=stamp(D0, 8))
    rules = load_compliance_rules(__import__("pathlib").Path(__file__).resolve().parents[1] / "config" / "compliance_rules.yaml")
    rules = replace(rules, maximum_issuer_concentration=Decimal("0.70"),
                    maximum_sector_concentration=Decimal("0.70"))
    compliance = ComplianceEngine(rules)
    engine = HistoricalDecisionEngine(mandate=mandate, instruments=instruments, config=config,
        bar_provider=bar_provider, calendar_sessions_by_instrument=calendars,
        ledger=ledger, compliance=compliance, orchestrator=orchestrator,
        liquidity_lookback_sessions=5, minimum_liquidity_sessions=1,
        maximum_volume_participation=Decimal("0.01"))
    adapter = HistoricalExecutionAdapter(mandate=mandate,
        instruments={item.instrument_id: item for item in instruments},
        calendar_sessions_by_instrument=calendars, execution_open_provider=execution_source,
        ledger=ledger, compliance=compliance)
    return mandate, instruments, config, ledger, compliance, engine, adapter, rows, execution_source


def test_six_agent_orchestrator_generates_explainable_version_bound_decision():
    mandate, instruments, config, ledger, compliance, engine, adapter, bars, source = setup()
    outcome = run_historical_cycle(engine, adapter, as_of=stamp(D2))
    decision = outcome.decision
    assert decision.status == "READY"
    report = decision.proposal_report
    assert report.client_profile.client_id == mandate.client_id
    assert report.market_analysis.as_of == decision.decision_timestamp
    assert report.target_allocation.target_weights
    assert report.risk_observations is not None
    assert report.proposed_orders.orders
    assert report.explanation and all(report.explanation)
    assert decision.proposal.expected_snapshot_version == decision.snapshot.version
    assert decision.compliance.allowed
    assert outcome.execution.status == "PARTIAL"
    assert outcome.execution.resulting_snapshot_version == ledger.state_version == 2
    assert source is not None


def test_decision_cut_withholds_decision_session_and_unknown_availability_bars():
    *_, engine, adapter, bars, source = setup()
    decision = engine.decide(as_of=stamp(D2))
    used_sessions = {date.fromisoformat(row.provenance["session_date"]) for row in decision.market_observations}
    assert D2 not in used_sessions and D3 not in used_sessions
    assert used_sessions == {D0, D1}

    *_, unknown_engine, _, _, _ = setup(unknown_availability=True)
    withheld = unknown_engine.decide(as_of=stamp(D2))
    assert D1 not in {date.fromisoformat(row.provenance["session_date"]) for row in withheld.market_observations
                      if row.instrument_id == IDS[0]}


def test_fill_session_open_is_not_loaded_during_decision_and_orders_are_frozen():
    mandate, instruments, config, ledger, compliance, engine, adapter, bars, source = setup()
    calls = []
    original_open = source.open_for
    source.open_for = lambda order, session: (calls.append((order.order.order_id, session)),
                                               original_open(order, session))[1]
    decision = engine.decide(as_of=stamp(D2))
    assert decision.status == "READY"
    assert calls == []
    assert all(item.order.quantity > 0 and item.order.order_id for item in decision.frozen_orders)
    frozen = {item.order.order_id: item.order.quantity for item in decision.frozen_orders}
    assert all(D3 not in item.liquidity_sessions and D4 not in item.liquidity_sessions
               for item in decision.frozen_orders)
    # The decision engine does not own or call the separate execution-open source.
    assert all(row.provenance["session_date"] != D3.isoformat() for row in decision.market_observations)
    result = adapter.execute(decision)
    assert len(calls) == len(decision.frozen_orders)
    assert result.status == "PARTIAL"
    assert {item.order_id: item.requested_quantity for item in result.outcomes} == frozen
    assert all(item.execution_session == D3 for item in result.outcomes)


def test_same_session_execution_is_rejected_and_first_later_session_is_used():
    _, _, _, _, _, engine, adapter, _, _ = setup()
    decision = engine.decide(as_of=stamp(D2))
    with pytest.raises(ValueError, match="same-session"):
        adapter.execute(decision, execution_session=D2)
    result = adapter.execute(decision, execution_session=D3)
    assert result.status == "PARTIAL"
    assert {out.execution_session for out in result.outcomes} == {D3}
    assert all(out.execution_timestamp > decision.decision_timestamp for out in result.outcomes)


def test_partial_fills_use_open_fees_slippage_and_reconcile_integer_cash():
    _, _, _, ledger, _, engine, adapter, _, _ = setup(volume=1_000)
    decision = engine.decide(as_of=stamp(D2))
    result = adapter.execute(decision)
    assert result.status == "PARTIAL"
    assert all(row.status == "PARTIAL" and row.filled_quantity == 10 for row in result.outcomes)
    # Alpha open 11,000 -> 11,006 paise after 5 bps slippage; 10 shares,
    # fee rounds half-up to 110 paise. Government open 10,500 -> 10,505,
    # 10 shares and 105 paise fee.
    alpha = next(row for row in result.outcomes if row.instrument_id == IDS[0])
    govt = next(row for row in result.outcomes if row.instrument_id == IDS[1])
    assert (alpha.reference_open_paise, alpha.execution_price_paise, alpha.gross_notional_paise,
            alpha.fee_paise, alpha.slippage_paise) == (11_000, 11_006, 110_060, 110, 60)
    assert (govt.reference_open_paise, govt.execution_price_paise, govt.gross_notional_paise,
            govt.fee_paise, govt.slippage_paise) == (10_500, 10_505, 105_050, 105, 50)
    assert ledger.cash_paise == 784_675
    assert ledger.holdings == {IDS[0]: 10, IDS[1]: 10}
    assert result.post_trade_compliance.allowed


def test_post_fill_compliance_observations_use_effective_fill_prices():
    class CaptureCompliance:
        def __init__(self, inner):
            self.inner = inner
            self.rules = inner.rules
            self.post_rows = ()
            self.post_as_of = None
        def evaluate(self, *args, **kwargs):
            return self.inner.evaluate(*args, **kwargs)
        def validate_post_trade(self, *args, **kwargs):
            self.post_rows = args[3]
            self.post_as_of = kwargs["as_of"]
            return self.inner.validate_post_trade(*args, **kwargs)

    mandate, instruments, config, ledger, original, _, _, bars, source = setup()
    capture = CaptureCompliance(original)
    engine = HistoricalDecisionEngine(mandate=mandate, instruments=instruments, config=config,
        bar_provider=InMemoryMarketBarProvider(bars, {i.instrument_id: i for i in instruments},
            {iid: (D0, D1, D2, D3, D4) for iid in IDS}),
        calendar_sessions_by_instrument={iid: (D0, D1, D2, D3, D4) for iid in IDS},
        ledger=ledger, compliance=capture, liquidity_lookback_sessions=5,
        minimum_liquidity_sessions=1, maximum_volume_participation=Decimal("0.01"))
    adapter = HistoricalExecutionAdapter(mandate=mandate, instruments={i.instrument_id:i for i in instruments},
        calendar_sessions_by_instrument={iid:(D0,D1,D2,D3,D4) for iid in IDS},
        execution_open_provider=source, ledger=ledger, compliance=capture)
    decision = engine.decide(as_of=stamp(D2)); result = adapter.execute(decision)
    assert result.post_trade_compliance.allowed
    rows = {row.instrument_id: row for row in capture.post_rows}
    for outcome in result.outcomes:
        assert rows[outcome.instrument_id].value == outcome.execution_price_paise
        assert rows[outcome.instrument_id].observed_at == outcome.execution_timestamp
    assert capture.post_as_of == stamp(D3, 9, 15)


def test_unavailable_open_and_insufficient_prior_liquidity_are_explicit():
    *_, engine, adapter, _, _ = setup(volume=0)
    decision = engine.decide(as_of=stamp(D2))
    result = adapter.execute(decision)
    assert result.status == "UNAVAILABLE"
    assert all(row.status == "UNAVAILABLE" and row.filled_quantity == 0 for row in result.outcomes)

    _, _, _, ledger, compliance, engine, _, bars, _ = setup()
    missing_fill_session = [bar for bar in bars if not (bar.session_date == D3 and bar.instrument_id == IDS[0])]
    calendars = {iid:(D0,D1,D2,D3,D4) for iid in IDS}
    source = InMemoryExecutionOpenProvider(missing_fill_session,
        {item.instrument_id:item for item in engine.instruments}, calendars)
    adapter = HistoricalExecutionAdapter(mandate=engine.mandate,
        instruments=engine.instrument_map, calendar_sessions_by_instrument=calendars,
        execution_open_provider=source, ledger=ledger, compliance=compliance)
    decision = engine.decide(as_of=stamp(D2)); result=adapter.execute(decision)
    alpha = next(row for row in result.outcomes if row.instrument_id == IDS[0])
    assert alpha.status == "UNAVAILABLE" and "missing" in alpha.reason

    _, _, _, ledger, compliance, engine, _, bars, _ = setup(unknown_execution_availability=True)
    calendars = {iid:(D0,D1,D2,D3,D4) for iid in IDS}
    source = InMemoryExecutionOpenProvider(bars,
        {item.instrument_id:item for item in engine.instruments}, calendars)
    adapter = HistoricalExecutionAdapter(mandate=engine.mandate,
        instruments=engine.instrument_map, calendar_sessions_by_instrument=calendars,
        execution_open_provider=source, ledger=ledger, compliance=compliance)
    unavailable_cycle = engine.decide(as_of=stamp(D2)); unavailable = adapter.execute(unavailable_cycle)
    alpha = next(row for row in unavailable.outcomes if row.instrument_id == IDS[0])
    assert alpha.status == "UNAVAILABLE" and "availability is unknown" in alpha.reason


def test_invalid_agent_proposal_is_rejected_by_compliance_without_account_mutation():
    class InvalidProposalOrchestrator:
        def propose(self, mandate, portfolio, instruments, provider, *, as_of):
            report = AgentOrchestrator().propose(mandate, portfolio, instruments, provider, as_of=as_of)
            bad_order = Order(IDS[0], "BUY", 1)
            bad = Proposal(mandate.client_id, portfolio.version, as_of, (bad_order,),
                           "fixture", "deliberately restricted order")
            rebalance = replace(report.proposed_orders, proposal=bad, orders=(bad_order,),
                                reasons=("fixture invalid order",))
            return replace(report, proposed_orders=rebalance)

    mandate, _, _, ledger, _, engine, adapter, _, _ = setup(instrument_restricted=True,
                                                              orchestrator=InvalidProposalOrchestrator())
    before = (ledger.cash_paise, dict(ledger.holdings), len(ledger.events))
    decision = engine.decide(as_of=stamp(D2))
    assert decision.status == "REJECTED" and not decision.compliance.allowed
    assert any("MANDATE-01" in reason for reason in decision.compliance.rejection_reasons)
    result = adapter.execute(decision)
    assert result.status == "REJECTED"
    assert (ledger.cash_paise, dict(ledger.holdings), len(ledger.events)) == before


def test_idempotent_fill_replay_and_version_conflict_do_not_double_apply():
    _, _, _, ledger, _, engine, adapter, _, _ = setup()
    decision = engine.decide(as_of=stamp(D2))
    first = adapter.execute(decision)
    state = (ledger.cash_paise, dict(ledger.holdings), len(ledger.events))
    again = adapter.execute(decision)
    assert again.replayed_idempotently
    assert (ledger.cash_paise, dict(ledger.holdings), len(ledger.events)) == state

    _, _, _, conflict_ledger, _, conflict_engine, conflict_adapter, _, _ = setup()
    stale = conflict_engine.decide(as_of=stamp(D2))
    conflict_ledger.cash_flow(event_id="intervening", session=D2, occurred_at=stamp(D2, 17),
                              amount_paise=1, reason="version conflict fixture")
    conflict = conflict_adapter.execute(stale)
    assert conflict.status == "CONFLICT"
    assert conflict_ledger.holdings == {}


def test_repeated_inputs_produce_identical_proposals_and_fills():
    _, _, _, ledger_a, _, engine_a, adapter_a, _, _ = setup()
    _, _, _, ledger_b, _, engine_b, adapter_b, _, _ = setup()
    decision_a = engine_a.decide(as_of=stamp(D2)); decision_b = engine_b.decide(as_of=stamp(D2))
    assert decision_a.proposal == decision_b.proposal
    result_a = adapter_a.execute(decision_a); result_b = adapter_b.execute(decision_b)
    assert result_a.outcomes == result_b.outcomes
    assert ledger_a.cash_paise == ledger_b.cash_paise
    assert ledger_a.holdings == ledger_b.holdings

