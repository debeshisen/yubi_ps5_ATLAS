from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

import pytest

from atlas.backtest import (
    ActionCoverage, BacktestAnalyticsConfig, BacktestConfig, BacktestRun,
    HistoricalBacktestRunner, RunArtifactStore,
)
from atlas.agents.orchestrator import AgentOrchestrator
from atlas.agents.rebalancer import RebalancingAgent
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.market_data.bars import InMemoryMarketBarProvider, OHLCBar
from atlas.market_data.corporate_actions import CorporateAction
from atlas.market_data.models import MarketObservation, ObservationKind
from atlas.models import ClientMandate, Instrument

IST = ZoneInfo("Asia/Kolkata")
D0, D1, D2, D3, D4 = (date(2026, 12, day) for day in (1, 2, 3, 4, 7))
EQUITY = "NSEEQ:LOOP"
GOVT = "NSEEQ:LOOP-GOVT"
HASHES = {"fixture-bars": "a"*64, "fixture-manifest": "b"*64}


def stamp(day, hour=16, minute=0):
    return datetime.combine(day, time(hour, minute), IST)


def setup(*, start=D2, end=D4, availability="same_day", volume=10_000,
          missing=(), unknown=(), actions=(), coverage=None, flows=None,
          data_rights=False, data_kind=ObservationKind.SYNTHETIC,
          hashes=HASHES, rebalance=1, rebalance_threshold=Decimal("0.05"),
          participation=Decimal("0.05"), artifact_root=None, readiness=None):
    instruments = (
        Instrument(EQUITY, "EQUITY", "INR", 1, "liquid", "Loop Ltd", "loop", "fixture", "paise_per_unit"),
        Instrument(GOVT, "GOVERNMENT_SECURITY", "INR", 1, "liquid", "Govt", "sovereign", "fixture", "paise_per_unit"),
    )
    instrument_map = {row.instrument_id: row for row in instruments}
    mandate = ClientMandate("LOOP-CLIENT", 1_000_000, "long term", "Moderate", 365,
        10_000, Decimal("0.70"), Decimal("0"), Decimal("0.70"),
        frozenset(instrument_map), frozenset(), Decimal("1"), 21)
    sessions = (D0, D1, D2, D3, D4)
    rows = []
    for iid in instrument_map:
        for day in sessions:
            if (iid, day) in missing:
                continue
            price = 10_000 if iid == EQUITY else 9_500
            if (iid, day) == (EQUITY, D3) and any(a.action_type == "BONUS" and a.effective_date == D4 for a in actions):
                price = 11_000
            if (iid, day) == (EQUITY, D4) and any(a.action_type == "BONUS" and a.effective_date == D4 for a in actions):
                price = 5_500
            if availability == "next_session":
                next_day = sessions[sessions.index(day)+1] if day != sessions[-1] else D4 + timedelta(days=1)
                available_at = datetime.combine(next_day, time(9, 15), IST)
            else:
                available_at = stamp(day, 15, 45)
            if (iid, day) in unknown:
                available_at = None
            opening = 10_000 if iid == EQUITY and day == D3 and price == 20_000 else price
            rows.append(OHLCBar(iid, day, opening, max(price, opening) + 200, min(price, opening) - 200, price,
                volume, 20, volume // 2, stamp(day, 15, 30), available_at,
                "INR", "paise_per_unit", "fixture.synthetic.bars",
                {"price_adjustment_status": "unadjusted", "fixture": "runner"},
                sha256(f"{iid}/{day}".encode()).hexdigest(), kind=data_kind))
    calendars = {iid: sessions for iid in instrument_map}
    provider = InMemoryMarketBarProvider(rows, instrument_map, calendars)
    rules = load_compliance_rules(Path(__file__).resolve().parents[1] / "config" / "compliance_rules.yaml")
    rules = replace(rules, maximum_issuer_concentration=Decimal("0.70"),
                    maximum_sector_concentration=Decimal("0.70"))
    config = BacktestConfig(start, end, tuple(instrument_map), sessions,
        rebalance_every_sessions=rebalance,
        availability_assumption_version="fixture-same-day-close-v1",
        data_hashes=hashes)
    run = BacktestRun("fixture-run", mandate, config)
    return HistoricalBacktestRunner(run=run, instruments=instruments,
        bar_provider=provider, calendar_sessions_by_instrument=calendars,
        execution_open_provider=None,
        compliance=ComplianceEngine(rules), actions=actions,
        action_coverage=coverage or ActionCoverage(True, True, True, True),
        analytics_config=BacktestAnalyticsConfig(0.0, 0.0, 252, 0.95),
        benchmark_observations=(), external_cash_flows_paise=flows or {},
        data_rights_confirmed=data_rights,
        artifact_store=RunArtifactStore(artifact_root or Path(tempfile.mkdtemp(prefix="atlas-loop-artifact-test-"))),
        readiness=readiness,
        orchestrator=AgentOrchestrator(rebalancer=RebalancingAgent(threshold=rebalance_threshold)),
        liquidity_lookback_sessions=5, minimum_liquidity_sessions=1,
        maximum_volume_participation=participation), rows, instruments, provider


def with_execution(runner, rows, instruments):
    from atlas.backtest.historical_execution import InMemoryExecutionOpenProvider
    source = InMemoryExecutionOpenProvider(rows, {x.instrument_id: x for x in instruments},
        {x.instrument_id: (D0, D1, D2, D3, D4) for x in instruments})
    runner.execution_open_provider = source
    return source


def test_multisession_runner_uses_later_session_fills_and_realized_nav_analytics():
    runner, rows, instruments, provider = setup()
    source = with_execution(runner, rows, instruments)
    calls = []
    source_open = source.open_for
    source.open_for = lambda order, session: (calls.append((order.order.order_id, session)),
                                               source_open(order, session))[1]
    result = runner.run()
    assert result.result.status == "COMPLETED"
    assert result.result.sessions_evaluated == 3
    assert len(result.decisions) == 3
    assert all(d.decision_timestamp.tzinfo is not None for d in result.decisions)
    ready = [d for d in result.decisions if d.status == "READY"]
    assert ready
    assert calls and all(session > decision.decision_timestamp.astimezone(IST).date()
                         for _, session in calls for decision in ready)
    assert {session for _, session in calls} <= {D3, D4}
    assert result.analytics is not None
    assert result.analytics.metrics["time_weighted_return"].status == "AVAILABLE"
    assert result.analytics.metrics["time_weighted_return"].value == pytest.approx(-0.0012)
    assert result.analytics.metrics["total_transaction_costs_paise"].value == 1_200
    assert result.analytics.metrics["turnover_paise"].value == 794_905
    from atlas.backtest.accounting import BacktestLedger
    replayed = BacktestLedger.replay(result.run.run_id, result.ledger_events)
    assert replayed.cash_paise == 204_300
    assert dict(replayed.holdings) == {EQUITY: 50, GOVT: 31}
    d3_nav = next(row for row in replayed.valuations if row.session_date == D3)
    assert (d3_nav.nav_paise, d3_nav.cash_paise, d3_nav.market_value_paise,
            d3_nav.receivables_paise) == (998_800, 204_300, 794_500, 0)
    assert result.data_classification == "synthetic"
    assert any("not actual Indian market performance" in reason for reason in result.reasons)
    assert all(row.session_date in (D2, D3, D4) for row in result.analytics.daily_returns)
    assert all(row.status != "AVAILABLE" or row.nav_paise == row.cash_paise + row.market_value_paise
               + row.receivables_paise for row in replayed.valuations)


def test_run_artifact_json_and_hash_are_deterministic():
    runner_a, rows_a, instruments_a, _ = setup()
    runner_b, rows_b, instruments_b, _ = setup()
    with_execution(runner_a, rows_a, instruments_a)
    with_execution(runner_b, rows_b, instruments_b)
    first, second = runner_a.run(), runner_b.run()
    assert first.to_json() == second.to_json()
    assert first.artifact_sha256 == second.artifact_sha256
    assert first.result.artifact_hashes == second.result.artifact_hashes
    assert first.manifest["decision_schedule_version"] == "every-n-sessions-from-run-start-v1"
    assert first.manifest["data_hashes"] == HASHES


def test_historical_data_is_blocked_before_market_simulation_without_rights_or_hashes():
    runner, rows, instruments, _ = setup(data_kind=ObservationKind.HISTORICAL, data_rights=False)
    with_execution(runner, rows, instruments)
    result = runner.run()
    assert result.result.status == "BLOCKED"
    assert result.result.sessions_evaluated == 0
    assert "permission is unconfirmed" in result.reasons[0]
    assert len(result.ledger_events) == 1  # run-scoped funding only; no market use or trade

    runner2, rows2, instruments2, _ = setup(data_kind=ObservationKind.HISTORICAL,
        data_rights=True, hashes={})
    with_execution(runner2, rows2, instruments2)
    blocked = runner2.run()
    assert blocked.result.status == "BLOCKED"
    assert "SHA-256 hashes" in blocked.reasons[0]


def test_restricted_action_coverage_blocks_total_return_metrics_but_preserves_run_events():
    runner, rows, instruments, _ = setup(coverage=ActionCoverage())
    with_execution(runner, rows, instruments)
    result = runner.run()
    assert result.result.status == "BLOCKED"
    assert result.analytics is not None
    assert result.analytics.metrics["time_weighted_return"].status == "RESTRICTED"
    assert any("complete dividend history is unavailable" in reason for reason in result.reasons)
    assert result.corporate_action_ledger_sha256


def test_bonus_effective_at_open_precedes_orders_and_version_conflict_is_explicit():
    bonus = CorporateAction(EQUITY, "BONUS", D4, stamp(D3, 16, 1), 1, 1,
        None, "https://example.test/bonus", "sourced fixture bonus")
    runner, rows, instruments, _ = setup(actions=(bonus,), rebalance_threshold=Decimal("0"))
    with_execution(runner, rows, instruments)
    result = runner.run()
    bonus_events = [event for event in result.ledger_events if event.event_type == "BONUS"]
    assert len(bonus_events) == 1
    assert bonus_events[0].session_date == D4
    d4_results = [batch for batch in result.executions if batch.status == "CONFLICT"]
    assert d4_results and all(batch.status == "CONFLICT" for batch in d4_results)
    replayed = __import__("atlas.backtest.accounting", fromlist=["BacktestLedger"]).BacktestLedger.replay(
        result.run.run_id, result.ledger_events)
    assert replayed.holdings[EQUITY] >= 2


def test_order_with_unknown_open_availability_is_unavailable_and_not_delayed():
    runner, rows, instruments, _ = setup(unknown=((EQUITY, D3),))
    with_execution(runner, rows, instruments)
    result = runner.run()
    d3_unavailable = [outcome for batch in result.executions for outcome in batch.outcomes
                   if outcome.instrument_id == EQUITY and outcome.execution_session == D3]
    assert d3_unavailable
    assert all(outcome.status == "UNAVAILABLE" for outcome in d3_unavailable)
    d3_order_ids = {outcome.order_id for outcome in d3_unavailable}
    assert not any(outcome.order_id in d3_order_ids and outcome.execution_session == D4
                   for batch in result.executions for outcome in batch.outcomes)


def test_missing_close_persists_unavailable_nav_without_forward_fill():
    runner, rows, instruments, _ = setup(unknown=((EQUITY, D4),))
    with_execution(runner, rows, instruments)
    result = runner.run()
    valuations = [event for event in result.ledger_events if event.event_type in {"VALUATION", "VALUATION_UNAVAILABLE"}]
    assert any(event.event_type == "VALUATION_UNAVAILABLE" and event.session_date == D4 for event in valuations)
    assert result.analytics is not None
    assert result.analytics.metrics["time_weighted_return"].status in {"UNAVAILABLE", "RESTRICTED"}


def test_run_interruption_returns_incomplete_without_analytics_or_future_fill():
    runner, rows, instruments, _ = setup()
    source = with_execution(runner, rows, instruments)
    calls = []
    original = source.open_for
    source.open_for = lambda order, session: (calls.append(session), original(order, session))[1]
    result = runner.run(max_sessions=1)
    assert result.result.status == "INCOMPLETE"
    assert result.result.sessions_evaluated == 1
    assert result.analytics is None
    assert calls == []
    assert any(outcome.status == "INCOMPLETE" for batch in result.executions for outcome in batch.outcomes)


def test_partial_fills_and_zero_liquidity_are_explicit_run_outcomes():
    partial, rows, instruments, _ = setup(volume=100)
    with_execution(partial, rows, instruments)
    partial_result = partial.run()
    first_batch = partial_result.executions[0]
    assert first_batch.status == "PARTIAL"
    assert all(outcome.status == "PARTIAL" and outcome.filled_quantity == 5
               for outcome in first_batch.outcomes)

    no_liquidity, rows2, instruments2, _ = setup(volume=0)
    with_execution(no_liquidity, rows2, instruments2)
    empty_result = no_liquidity.run()
    assert all(outcome.status == "UNAVAILABLE"
               for batch in empty_result.executions for outcome in batch.outcomes if outcome.requested_quantity)
    assert not any(event.event_type == "TRADE" for event in empty_result.ledger_events)


def test_action_published_after_effective_open_blocks_ambiguous_entitlement():
    late_bonus = CorporateAction(EQUITY, "BONUS", D3, stamp(D3, 15, 50), 1, 1,
        None, "https://example.test/late-bonus", "late publication fixture")
    runner, rows, instruments, _ = setup(actions=(late_bonus,))
    with_execution(runner, rows, instruments)
    result = runner.run()
    assert result.result.status == "BLOCKED"
    assert any("entitlement timing cannot be reconstructed safely" in reason for reason in result.reasons)
    assert not any(event.event_type == "BONUS" for event in result.ledger_events)


def test_phase5_repository_is_unchanged_by_run_scoped_simulation(tmp_path):
    from atlas.execution.repository import StateRepository
    runner, rows, instruments, _ = setup()
    with_execution(runner, rows, instruments)
    repository = StateRepository(tmp_path / "authoritative.sqlite3")
    with repository.transaction() as connection:
        repository.initialize_account(connection, runner.mandate.client_id,
            runner.mandate.initial_investment_paise, stamp(D0, 8))
    before_snapshot = repository.load_snapshot(runner.mandate.client_id)
    before_events = repository.events(runner.mandate.client_id)
    result = runner.run()
    assert result.ledger_events and result.ledger_events[0].event_type == "FUNDING"
    assert repository.load_snapshot(runner.mandate.client_id) == before_snapshot
    assert repository.events(runner.mandate.client_id) == before_events


def test_external_cash_flow_is_ledger_event_and_post_flow_accounting_input():
    runner, rows, instruments, _ = setup(flows={D3: 100_000})
    with_execution(runner, rows, instruments)
    result = runner.run()
    flows = [event for event in result.ledger_events if event.event_type == "CASH_FLOW"]
    assert len(flows) == 1 and flows[0].payload["amount_paise"] == 100_000
    assert flows[0].session_date == D3
    assert result.analytics is not None
    # Snapshot version binding prevents a previously frozen order from silently
    # resizing against a newly injected cash balance at the execution open.
    assert any(batch.status == "CONFLICT" for batch in result.executions)

