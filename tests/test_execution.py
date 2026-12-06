from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import threading

import pytest

from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import CostModel, TurnoverEvent, load_compliance_rules
from atlas.execution.broker import BrokerSimulator
from atlas.execution.repository import StateRepository
from atlas.execution.service import ExecutionService
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import ClientMandate, Order, PortfolioSnapshot, Proposal

UTC = timezone.utc
NOW = datetime(2025, 6, 5, 16, 0, tzinfo=UTC)
SESSION = 310


@pytest.fixture
def execution_env(settings, tmp_path):
    instruments = instruments_from_settings(settings)
    instrument_map = {item.instrument_id: item for item in instruments}
    template = next(item for item in generate_client_mandates(settings) if item.risk_profile == "Moderate")
    mandate = ClientMandate(**{**template.__dict__, "initial_investment_paise": 10_000_000,
        "minimum_liquidity_paise": 1_000_000, "maximum_equity_exposure": Decimal("0.60"),
        "minimum_fixed_income_exposure": Decimal("0.20"), "maximum_asset_concentration": Decimal("0.50"),
        "maximum_turnover": Decimal("0.50"), "permitted_instruments": frozenset(instrument_map)})
    observed = NOW - timedelta(hours=1)
    available = NOW - timedelta(minutes=30)
    observations = tuple(MarketObservation(iid, observed, available, 100_000, "INR", "paise_per_unit",
        "synthetic-execution-test", ObservationKind.SYNTHETIC, {"seed": "33", "fixture": "execution"},
        frozenset({QualityFlag.SYNTHETIC})) for iid in instrument_map)
    rules = load_compliance_rules(Path(__file__).resolve().parents[1] / "config" / "compliance_rules.yaml")
    repository = StateRepository(tmp_path / "atlas.sqlite3")
    broker = BrokerSimulator(instrument_map, rules.cost_model)
    service = ExecutionService(repository, ComplianceEngine(rules), broker)
    service.open_account(mandate, timestamp=NOW - timedelta(days=1))
    return mandate, instruments, observations, rules, repository, service, broker


def make_proposal(mandate, *, version=0, quantity=30, instrument="GOI_SYNTH_GSEC_01", proposal_id="", order_id="", timestamp=NOW):
    order = Order(instrument, "BUY", quantity, order_id=order_id)
    return Proposal(mandate.client_id, version, timestamp, (order,), "test-agent", "test order for execution integration", proposal_id)


def test_valid_full_execution_state_ledger_hash_and_replay(execution_env):
    mandate, instruments, observations, _, repository, service, _ = execution_env
    proposal = make_proposal(mandate, quantity=30, proposal_id="full-1", order_id="full-order-1")
    result = service.execute(mandate, proposal, instruments, observations, trading_session=SESSION)
    state = service.current_snapshot(mandate.client_id)
    replay = repository.reconstruct(mandate.client_id)
    assert result.status == "FILLED"
    assert result.filled_quantities == {"full-order-1": 30}
    assert result.resulting_snapshot_version == 1
    assert state == replay
    assert state.positions["GOI_SYNTH_GSEC_01"] == 30
    assert state.cash_paise < mandate.initial_investment_paise
    assert result.transaction_cost_paise > 0 and result.slippage_paise > 0
    assert result.average_execution_prices_paise["full-order-1"] > 100_000
    assert result.itemized_costs["full-order-1"]["fees_paise"] == result.transaction_cost_paise
    assert repository.verify_ledger(mandate.client_id) == (True, ())
    assert any(event["event_type"] == "FILL" for event in repository.events(mandate.client_id))


def test_partial_fill_commits_actual_quantity_and_releases_unused_turnover(execution_env):
    mandate, instruments, observations, rules, repository, _, _ = execution_env
    partial_broker = BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model,
        max_fill_quantities={"partial-order": 25})
    service = ExecutionService(repository, ComplianceEngine(rules), partial_broker)
    proposal = make_proposal(mandate, quantity=30, proposal_id="partial-1", order_id="partial-order")
    result = service.execute(mandate, proposal, instruments, observations, trading_session=SESSION)
    events = repository.events(mandate.client_id)
    assert result.status == "PARTIAL"
    assert result.filled_quantities == {"partial-order": 25}
    assert result.unfilled_quantities == {"partial-order": 5}
    assert result.order_statuses["partial-order"] == "PARTIAL"
    assert result.turnover_after_paise == 2_500_000
    assert any(e["event_type"] == "RESIDUAL_CANCELLED" and e["quantity"] == 5 for e in events)
    assert any(e["event_type"] == "TURNOVER_RESERVATION_RELEASED" and
               __import__("json").loads(e["payload_json"])["released_unused_paise"] == 500_000 for e in events)
    turnover = repository._connect()
    try:
        row = turnover.execute("SELECT SUM(gross_notional_paise) FROM turnover_events WHERE client_id=?", (mandate.client_id,)).fetchone()
        assert row[0] == 2_500_000
        reservations = turnover.execute("SELECT COUNT(*) FROM turnover_reservations WHERE client_id=?", (mandate.client_id,)).fetchone()[0]
        assert reservations == 0
    finally:
        turnover.close()


@pytest.mark.parametrize("case", ["cash", "holdings", "stale", "version"])
def test_rejections_leave_authoritative_snapshot_unchanged(execution_env, case):
    mandate, instruments, observations, _, repository, service, _ = execution_env
    before = service.current_snapshot(mandate.client_id)
    proposal = make_proposal(mandate, version=1 if case == "version" else 0,
        quantity=200 if case == "cash" else 1, instrument="GOI_SYNTH_GSEC_01" if case != "holdings" else "NSE_SYNTH_EQUITY_01",
        proposal_id=f"reject-{case}")
    rows = observations
    if case == "stale":
        rows = tuple(replace(row, observed_at=NOW - timedelta(days=20), available_at=NOW - timedelta(days=19))
                     if row.instrument_id == proposal.orders[0].instrument_id else row for row in observations)
    if case == "holdings":
        proposal = Proposal(mandate.client_id, 0, NOW, (Order("NSE_SYNTH_EQUITY_01", "SELL", 1),),
                            "test-agent", "attempted sale without holdings", f"reject-{case}")
    result = service.execute(mandate, proposal, instruments, rows, trading_session=SESSION)
    after = service.current_snapshot(mandate.client_id)
    assert result.status == "REJECTED"
    assert after == before
    assert not any(event["event_type"] == "FILL" for event in repository.events(mandate.client_id))
    assert repository.verify_ledger(mandate.client_id)[0]


def test_broker_rejection_releases_reservation_and_can_retry_new_proposal(execution_env):
    mandate, instruments, observations, rules, repository, _, _ = execution_env
    rejected_broker = BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model,
        rejected_instruments=("GOI_SYNTH_GSEC_01",))
    service = ExecutionService(repository, ComplianceEngine(rules), rejected_broker)
    first = service.execute(mandate, make_proposal(mandate, proposal_id="broker-reject"), instruments,
                            observations, trading_session=SESSION)
    assert first.status == "REJECTED"
    assert first.order_statuses["broker-reject:order:1"] == "REJECTED"
    assert service.current_snapshot(mandate.client_id).version == 0
    db = repository._connect()
    try:
        assert db.execute("SELECT COUNT(*) FROM turnover_reservations").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM turnover_events").fetchone()[0] == 0
    finally:
        db.close()
    service.broker = BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model)
    retry = service.execute(mandate, make_proposal(mandate, proposal_id="broker-retry"), instruments,
                            observations, trading_session=SESSION)
    assert retry.status == "FILLED"


@pytest.mark.parametrize("actual_cost", ["fee", "slippage"])
def test_actual_costs_or_slippage_can_fail_post_trade_and_rollback(execution_env, actual_cost):
    mandate, instruments, observations, rules, repository, _, _ = execution_env
    generous_rules = replace(rules, maximum_issuer_concentration=Decimal("0.99"), maximum_sector_concentration=Decimal("0.99"))
    mandate = replace(mandate, maximum_asset_concentration=Decimal("0.95"), maximum_turnover=Decimal("0.99"))
    if actual_cost == "fee":
        broker_cost = replace(rules.cost_model, transaction_cost_bps=Decimal("800"))
        quantity = 84
    else:
        broker_cost = replace(rules.cost_model, slippage_bps=Decimal("600"))
        quantity = 85
    broker = BrokerSimulator({x.instrument_id: x for x in instruments}, broker_cost)
    service = ExecutionService(repository, ComplianceEngine(generous_rules), broker)
    before = service.current_snapshot(mandate.client_id)
    result = service.execute(mandate, make_proposal(mandate, quantity=quantity, proposal_id=f"actual-{actual_cost}"),
        instruments, observations, trading_session=SESSION)
    assert result.status == "REJECTED"
    assert any("CASH-02" in reason for reason in result.reasons)
    assert service.current_snapshot(mandate.client_id) == before
    assert not any(event["event_type"] == "FILL" for event in repository.events(mandate.client_id))


def test_stale_retry_is_idempotent_and_explicit_order_ids_are_unique(execution_env):
    mandate, instruments, observations, _, repository, service, _ = execution_env
    proposal = make_proposal(mandate, proposal_id="idem-1", order_id="unique-order")
    first = service.execute(mandate, proposal, instruments, observations, trading_session=SESSION)
    second = service.execute(mandate, proposal, instruments, observations, trading_session=SESSION)
    assert first.status == "FILLED"
    assert second.status == "FILLED" and second.replayed_idempotently
    assert service.current_snapshot(mandate.client_id).version == 1
    changed = make_proposal(mandate, quantity=29, proposal_id="idem-1", order_id="unique-order")
    conflict = service.execute(mandate, changed, instruments, observations, trading_session=SESSION)
    assert conflict.status == "REJECTED" and any("IDEMPOTENCY-01" in x for x in conflict.reasons)
    reused_order = make_proposal(mandate, version=1, proposal_id="idem-2", order_id="unique-order")
    duplicate_order = service.execute(mandate, reused_order, instruments, observations, trading_session=SESSION)
    assert duplicate_order.status == "REJECTED" and any("ORDER-ID-02" in x for x in duplicate_order.reasons)
    assert repository.verify_ledger(mandate.client_id)[0]


def test_duplicate_order_ids_within_batch_rejected(execution_env):
    mandate, instruments, observations, _, repository, service, _ = execution_env
    p = Proposal(mandate.client_id, 0, NOW,
        (Order("GOI_SYNTH_GSEC_01", "BUY", 5, order_id="duplicate"),
         Order("GOI_SYNTH_GSEC_02", "BUY", 5, order_id="duplicate")),
        "test-agent", "duplicate IDs", "duplicate-order-proposal")
    result = service.execute(mandate, p, instruments, observations, trading_session=SESSION)
    assert result.status == "REJECTED" and any("ORDER-ID-01" in x for x in result.reasons)
    assert service.current_snapshot(mandate.client_id).version == 0


def test_same_client_concurrency_observes_first_turnover_before_approval(execution_env):
    mandate, instruments, observations, rules, repository, _, _ = execution_env
    entered, release = threading.Event(), threading.Event()
    delegate = BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model)

    class BlockingBroker:
        def simulate(self, proposal, prices, order_ids):
            if proposal.proposal_id == "concurrent-first":
                entered.set()
                assert release.wait(5)
            return delegate.simulate(proposal, prices, order_ids)

    service = ExecutionService(repository, ComplianceEngine(rules), BlockingBroker())
    first_proposal = make_proposal(mandate, quantity=30, proposal_id="concurrent-first")
    second_proposal = make_proposal(mandate, version=1, quantity=25, proposal_id="concurrent-second")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(service.execute, mandate, first_proposal, instruments, observations, trading_session=SESSION)
        assert entered.wait(5)
        second_future = pool.submit(service.execute, mandate, second_proposal, instruments, observations, trading_session=SESSION)
        release.set()
        first = first_future.result(timeout=10)
        second = second_future.result(timeout=10)
    assert first.status == "FILLED"
    assert second.status == "REJECTED"
    assert any("TURNOVER-02" in reason for reason in second.reasons)
    assert service.current_snapshot(mandate.client_id).version == 1


def test_different_client_accounts_are_isolated_concurrently(execution_env):
    mandate, instruments, observations, rules, repository, service, _ = execution_env
    other = replace(mandate, client_id="CLIENT-OTHER")
    service.open_account(other, timestamp=NOW - timedelta(days=1))
    proposals = [make_proposal(mandate, proposal_id="client-a"), make_proposal(other, proposal_id="client-b")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda p: service.execute(mandate if p.client_id == mandate.client_id else other,
            p, instruments, observations, trading_session=SESSION), proposals))
    assert [result.status for result in results] == ["FILLED", "FILLED"]
    assert service.current_snapshot(mandate.client_id).positions != {}
    assert service.current_snapshot(other.client_id).positions != {}
    assert repository.verify_ledger(mandate.client_id)[0] and repository.verify_ledger(other.client_id)[0]


def test_turnover_expiry_cashflow_and_restart_recovery(execution_env):
    mandate, instruments, observations, rules, repository, service, _ = execution_env
    with repository.transaction() as connection:
        connection.execute("INSERT INTO turnover_reservations VALUES(?,?,?,?,?)",
            ("old-reservation", mandate.client_id, 50, 9_000_000, NOW.isoformat()))
    p = make_proposal(mandate, quantity=30, proposal_id="expiry-test")
    result = service.execute(mandate, p, instruments, observations, trading_session=SESSION)
    assert result.status == "FILLED"
    assert result.turnover_before_paise == 0
    assert any(row["event_type"] == "TURNOVER_RESERVATION_EXPIRED" for row in repository.events(mandate.client_id))
    state = service.apply_cash_flow(mandate, 25_000, timestamp=NOW + timedelta(minutes=1), trading_session=SESSION)
    assert state.cash_paise == repository.reconstruct(mandate.client_id).cash_paise
    restarted_repo = StateRepository(repository.database_path)
    restarted_service = ExecutionService(restarted_repo, ComplianceEngine(rules), BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model))
    assert restarted_service.current_snapshot(mandate.client_id) == state
    replay = restarted_service.execute(mandate, p, instruments, observations, trading_session=SESSION)
    assert replay.replayed_idempotently and replay.status == "FILLED"


def test_failure_injection_rolls_back_state_and_fill_events(execution_env):
    mandate, instruments, observations, rules, repository, _, _ = execution_env
    def inject(stage):
        if stage == "after_fill_ledger":
            raise RuntimeError("injected database-stage failure")
    service = ExecutionService(repository, ComplianceEngine(rules),
        BrokerSimulator({x.instrument_id: x for x in instruments}, rules.cost_model), failure_injector=inject)
    before = service.current_snapshot(mandate.client_id)
    result = service.execute(mandate, make_proposal(mandate, proposal_id="rollback-test"),
        instruments, observations, trading_session=SESSION)
    assert result.status == "FAILED"
    assert service.current_snapshot(mandate.client_id) == before
    assert not any(event["event_type"] == "FILL" for event in repository.events(mandate.client_id))
    assert any(event["event_type"] == "EXECUTION_FAILURE" for event in repository.events(mandate.client_id))
    assert repository.verify_ledger(mandate.client_id)[0]


def test_ledger_detects_tampering_and_reordered_or_missing_events(execution_env):
    mandate, instruments, observations, _, repository, service, _ = execution_env
    service.execute(mandate, make_proposal(mandate, proposal_id="tamper-test"), instruments,
        observations, trading_session=SESSION)
    db = sqlite3.connect(repository.database_path)
    try:
        db.execute("UPDATE ledger_events SET quantity=quantity+1 WHERE client_id=? AND event_type='FILL'", (mandate.client_id,))
        db.commit()
    finally:
        db.close()
    valid, issues = repository.verify_ledger(mandate.client_id)
    assert not valid and any("hash mismatch" in issue for issue in issues)

    # Clean account in a second database then remove an interior event to test chain and sequence gaps.
    other_db = StateRepository(Path(repository.database_path).parent / "missing.sqlite3")
    other_service = ExecutionService(other_db, service.compliance,
        BrokerSimulator({x.instrument_id: x for x in instruments}, service.broker.cost_model))
    other_service.open_account(mandate, timestamp=NOW - timedelta(days=1))
    other_service.execute(mandate, make_proposal(mandate, proposal_id="missing-test"), instruments,
        observations, trading_session=SESSION)
    db = sqlite3.connect(other_db.database_path)
    try:
        db.execute("DELETE FROM ledger_events WHERE client_id=? AND client_seq=2", (mandate.client_id,))
        db.commit()
    finally:
        db.close()
    valid, issues = other_db.verify_ledger(mandate.client_id)
    assert not valid and any("missing or reordered" in issue or "head sequence" in issue for issue in issues)
