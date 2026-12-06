import json
from hashlib import sha256

import pytest

from atlas.backtest import BacktestAuditor
from atlas.compliance.engine import ComplianceEngine
from atlas.execution.service import ExecutionService
from test_backtest_audit_readiness import _artifact
from test_execution import execution_env as _execution_env, make_proposal


def _load_execution_env(settings, tmp_path):
    return _execution_env.__wrapped__(settings, tmp_path)


def test_real_execution_service_rolls_back_failure_and_duplicate_requests_are_idempotent(settings, tmp_path):
    mandate, instruments, observations, rules, repository, _, broker = _load_execution_env(settings, tmp_path)
    before = repository.load_snapshot(mandate.client_id)
    failing = ExecutionService(repository, ComplianceEngine(rules),
        broker, failure_injector=lambda stage: (_ for _ in ()).throw(RuntimeError("fault injection"))
        if stage == "after_state_update" else None)
    proposal = make_proposal(mandate, version=before.version, proposal_id="phase8-atomic", order_id="phase8-order")
    failed = failing.execute(mandate, proposal, instruments, observations, trading_session=910)
    after = repository.load_snapshot(mandate.client_id)
    assert failed.status == "FAILED"
    assert after == before
    assert repository.verify_ledger(mandate.client_id)[0]

    service = ExecutionService(repository, ComplianceEngine(rules), broker)
    accepted = make_proposal(mandate, version=before.version, proposal_id="phase8-idempotent", order_id="phase8-order-2")
    first = service.execute(mandate, accepted, instruments, observations, trading_session=910)
    snapshot_after_first = repository.load_snapshot(mandate.client_id)
    second = service.execute(mandate, accepted, instruments, observations, trading_session=910)
    assert first.status in {"FILLED", "PARTIAL"}
    assert second.replayed_idempotently
    assert repository.load_snapshot(mandate.client_id) == snapshot_after_first
    assert repository.verify_ledger(mandate.client_id) == (True, ())


def test_real_execution_service_rejects_stale_version_without_state_mutation(settings, tmp_path):
    mandate, instruments, observations, _, repository, service, _ = _load_execution_env(settings, tmp_path)
    current = repository.load_snapshot(mandate.client_id)
    stale = make_proposal(mandate, version=current.version + 1, proposal_id="phase8-stale", order_id="phase8-stale-order")
    result = service.execute(mandate, stale, instruments, observations, trading_session=911)
    assert result.status == "REJECTED"
    assert repository.load_snapshot(mandate.client_id) == current
    assert repository.verify_ledger(mandate.client_id)[0]


def test_independent_auditor_detects_malformed_artifact_without_repair(tmp_path):
    _, path, _ = _artifact(tmp_path)
    before = path.read_bytes()
    path.write_bytes(b"{truncated invalid json")
    after_corruption = path.read_bytes()
    report = BacktestAuditor().audit(path)
    assert report.status == "INVALID"
    assert report.findings and report.findings[0].code == "ARTIFACT_INTEGRITY"
    assert path.read_bytes() == after_corruption
    assert before != after_corruption


def test_independent_auditor_detects_inconsistent_summary_even_with_outer_hash(tmp_path):
    _, path, files = _artifact(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["result"]["sessions_evaluated"] += 99
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    path.write_bytes(encoded)
    path.with_name("run.sha256").write_text(sha256(encoded).hexdigest() + "\n", encoding="ascii")
    report = BacktestAuditor().audit(path, dataset_files=files)
    assert report.status == "INVALID"
    assert any(item.code == "SESSION_SUMMARY" for item in report.findings)
    assert path.read_bytes() == encoded

