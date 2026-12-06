import json
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from atlas.backtest import ActionCoverage, BacktestAuditor, RunArtifactStore, evaluate_historical_readiness
from atlas.backtest.contracts import BacktestConfig

from test_backtest_runner import D2, D3, D4, IST, HASHES, setup, stamp, with_execution
from atlas.market_data.models import MarketObservation, ObservationKind
from atlas.market_data.corporate_actions import CorporateAction


def _artifact(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    raw_file = tmp_path / "bars.data"
    processed_file = tmp_path / "bars.processed"
    raw_file.write_bytes(b"synthetic raw fixture v1")
    processed_file.write_bytes(b"synthetic processed fixture v1")
    hashes = {"raw-bars": sha256(raw_file.read_bytes()).hexdigest(),
              "processed-bars": sha256(processed_file.read_bytes()).hexdigest()}
    store_root = tmp_path / "artifacts"
    runner, rows, instruments, _ = setup(hashes=hashes, artifact_root=store_root)
    with_execution(runner, rows, instruments)
    artifact = runner.run()
    path = runner.artifact_store.path_for(artifact.run.run_id)
    return artifact, path, {"raw-bars": raw_file, "processed-bars": processed_file}


def _rewrite(path: Path, edit):
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    path.write_bytes(encoded)
    path.with_name("run.sha256").write_text(sha256(encoded).hexdigest() + "\n", encoding="ascii")


def _rehash_signed_chain(data):
    previous = "0" * 64
    for index, event in enumerate(data["ledger_events"], 1):
        event["sequence"] = index
        event["previous_hash"] = previous
        body = {"sequence": index, "event_id": event["event_id"], "event_type": event["event_type"],
            "session_date": event["session_date"], "occurred_at": event["occurred_at"],
            "payload": event["payload"], "source": event["source"],
            "provenance": event["provenance"], "previous_hash": previous}
        previous = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        event["event_hash"] = previous
    data["manifest"]["event_ledger_sha256"] = previous
    data["result"]["artifact_hashes"]["event_ledger"] = previous
    manifest_bytes = json.dumps(data["manifest"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    data["result"]["artifact_hashes"]["manifest"] = sha256(manifest_bytes).hexdigest()


def test_persisted_artifact_audits_valid_and_audit_does_not_mutate_it(tmp_path):
    artifact, path, dataset_files = _artifact(tmp_path)
    before = path.read_bytes()
    report = BacktestAuditor().audit(path, dataset_files=dataset_files)
    assert report.status == "VALID"
    assert report.run_id == artifact.run.run_id
    assert report.ledger_event_count == len(artifact.ledger_events)
    assert path.read_bytes() == before
    assert any(row.code == "AUDIT_SCOPE" for row in report.findings)


@pytest.mark.parametrize("mutation", ["modified", "deleted", "reordered", "duplicated"])
def test_raw_event_tampering_is_detected_even_if_outer_digest_is_recomputed(tmp_path, mutation):
    _, path, dataset_files = _artifact(tmp_path)
    def alter(data):
        events = data["ledger_events"]
        if mutation == "modified":
            events[0]["payload"]["amount_paise"] += 1
        elif mutation == "deleted":
            del events[1]
        elif mutation == "reordered":
            events[1], events[2] = events[2], events[1]
        else:
            events.insert(1, dict(events[1]))
    _rewrite(path, alter)
    report = BacktestAuditor().audit(path, dataset_files=dataset_files)
    assert report.status == "INVALID"
    assert any(row.severity == "INVALID" for row in report.findings)


def test_modified_nav_fee_metric_action_and_timing_records_are_detected(tmp_path):
    _, path, dataset_files = _artifact(tmp_path)
    def corrupt(data):
        trade = next(e for e in data["ledger_events"] if e["event_type"] == "TRADE")
        trade["payload"]["fee_paise"] += 5
        nav = next((e for e in data["ledger_events"] if e["event_type"] == "VALUATION"), None)
        if nav: nav["payload"]["nav_paise"] += 500
        metric = data["analytics"]["metrics"]["time_weighted_return"]
        metric["value"] = 0.25
        fill = next(o for batch in data["executions"] for o in batch["outcomes"] if o["filled_quantity"])
        fill["execution_session"] = fill["execution_session"]  # preserved to test linked raw economics below
        data["manifest"]["corporate_actions"].append({"event_id": "forged"})
    _rewrite(path, corrupt)
    report = BacktestAuditor().audit(path, dataset_files=dataset_files)
    assert report.status == "INVALID"
    codes = {row.code for row in report.findings}
    assert "ACTION_HASH" in codes
    assert "ECONOMIC_RECONCILIATION" in codes or "METRIC_MISMATCH" in codes


def test_rehashed_forged_trade_holdings_and_balances_still_fail_reconstruction(tmp_path):
    _, path, dataset_files = _artifact(tmp_path)
    def corrupt(data):
        trade = next(e for e in data["ledger_events"] if e["event_type"] == "TRADE")
        trade["payload"]["quantity"] += 1
        nav = next((e for e in data["ledger_events"] if e["event_type"] == "VALUATION"), None)
        if nav: nav["payload"]["cash_paise"] += 100
        _rehash_signed_chain(data)
    _rewrite(path, corrupt)
    report = BacktestAuditor().audit(path, dataset_files=dataset_files)
    assert report.status == "INVALID"
    assert any(row.code in {"ECONOMIC_RECONCILIATION", "FILL_RECONCILIATION", "METRIC_MISMATCH"}
               for row in report.findings)


def test_auditor_rejects_performance_metrics_when_action_coverage_is_incomplete(tmp_path):
    _, path, dataset_files = _artifact(tmp_path)
    def corrupt(data):
        data["manifest"]["action_coverage"]["dividends_complete"] = False
        _rehash_signed_chain(data)
    _rewrite(path, corrupt)
    report = BacktestAuditor().audit(path, dataset_files=dataset_files)
    assert report.status == "INVALID"
    assert any(row.code == "ACTION_COVERAGE_METRIC_GATE" for row in report.findings)


def test_dataset_hash_mismatch_and_missing_artifacts_are_explicit(tmp_path):
    _, path, files = _artifact(tmp_path)
    files["raw-bars"].write_bytes(b"altered")
    report = BacktestAuditor().audit(path, dataset_files=files)
    assert report.status == "INVALID"
    assert any(row.code == "DATASET_HASH_MISMATCH" for row in report.findings)
    missing = BacktestAuditor().audit(tmp_path / "no-such-run.json")
    assert missing.status == "INCONCLUSIVE"
    assert missing.findings[0].code == "ARTIFACT_MISSING"


def test_artifact_store_never_overwrites_an_existing_run_id(tmp_path):
    _, path, _ = _artifact(tmp_path)
    _, second_path, _ = _artifact(tmp_path / "second")
    assert path != second_path
    # Same store and same run ID is a conflict; it cannot overwrite prior evidence.
    runner, rows, instruments, _ = setup(artifact_root=path.parent.parent)
    with_execution(runner, rows, instruments)
    with pytest.raises(FileExistsError):
        runner.run()


def test_interrupted_artifact_keeps_incomplete_status_and_has_no_final_metrics(tmp_path):
    raw_file = tmp_path / "raw"; raw_file.write_bytes(b"r")
    hashes = {"raw": sha256(raw_file.read_bytes()).hexdigest()}
    runner, rows, instruments, _ = setup(hashes=hashes, artifact_root=tmp_path / "runs")
    with_execution(runner, rows, instruments)
    artifact = runner.run(max_sessions=1)
    report = BacktestAuditor().audit(runner.artifact_store.path_for(artifact.run.run_id),
        dataset_files={"raw": raw_file})
    assert artifact.result.status == "INCOMPLETE"
    assert artifact.analytics is None
    assert report.status == "VALID"


def test_auditor_reconstructs_sourced_bonus_entitlement(tmp_path):
    raw_file = tmp_path / "raw"; raw_file.write_bytes(b"bonus fixture")
    hashes = {"raw": sha256(raw_file.read_bytes()).hexdigest()}
    bonus = CorporateAction("NSEEQ:LOOP", "BONUS", D4, stamp(D3, 16, 1), 1, 1,
        None, "https://example.test/bonus", "sourced synthetic test fixture")
    runner, rows, instruments, _ = setup(hashes=hashes, actions=(bonus,),
        artifact_root=tmp_path / "runs", rebalance_threshold=Decimal("0"))
    with_execution(runner, rows, instruments)
    artifact = runner.run()
    assert any(event.event_type == "BONUS" for event in artifact.ledger_events)
    report = BacktestAuditor().audit(runner.artifact_store.path_for(artifact.run.run_id),
        dataset_files={"raw": raw_file})
    assert report.status == "VALID", report.findings


def test_missing_benchmark_observation_and_changed_metric_fail_independent_comparison(tmp_path):
    raw_file = tmp_path / "raw"; raw_file.write_bytes(b"benchmark data fixture")
    hashes = {"raw": sha256(raw_file.read_bytes()).hexdigest()}
    runner, rows, instruments, _ = setup(hashes=hashes, artifact_root=tmp_path / "runs")
    runner.benchmark_observations = tuple(MarketObservation("NIFTY:50:TRI", stamp(day, 15, 30),
        stamp(day, 15, 45), Decimal(value), "INDEX", "index_points", "fixture.tri",
        ObservationKind.HISTORICAL, {"return_type": "total_return"})
        for day, value in ((D2,"100"),(D3,"101"),(D4,"99")))
    with_execution(runner, rows, instruments)
    artifact = runner.run()
    path = runner.artifact_store.path_for(artifact.run.run_id)
    def corrupt(data):
        data["manifest"]["benchmark_observations"] = [row for row in data["manifest"]["benchmark_observations"]
            if row["observed_at"][:10] != D3.isoformat()]
        data["analytics"]["metrics"]["time_weighted_return"]["value"] = 0.5
    _rewrite(path, corrupt)
    report = BacktestAuditor().audit(path, dataset_files={"raw": raw_file})
    assert report.status == "INVALID"
    codes = {row.code for row in report.findings}
    assert "BENCHMARK_RETURN_ALIGNMENT" in codes or "BENCHMARK_RETURN_COVERAGE" in codes
    assert "METRIC_MISMATCH" in codes


@pytest.mark.parametrize("field", ["execution_timestamp", "execution_session"])
def test_incorrect_decision_execution_timing_is_detected(tmp_path, field):
    _, path, files = _artifact(tmp_path)
    def corrupt(data):
        fill = next(o for batch in data["executions"] for o in batch["outcomes"] if o["filled_quantity"])
        fill[field] = fill["execution_session"] if field == "execution_timestamp" else D2.isoformat()
        if field == "execution_timestamp": fill[field] = D3.isoformat() + "T16:00:00+05:30"
    _rewrite(path, corrupt)
    report = BacktestAuditor().audit(path, dataset_files=files)
    assert report.status == "INVALID"
    assert any(row.code.startswith("EXECUTION_") for row in report.findings)


def test_actual_supplied_data_readiness_reports_coverage_and_permissions_blockers(tmp_path):
    data_root = Path(__file__).resolve().parents[1] / "data"
    benchmark_file = data_root / "processed/benchmarks/history.jsonl"
    dates = set()
    for line in benchmark_file.read_text(encoding="utf-8").splitlines():
        if not line.strip(): continue
        row = json.loads(line)["observation"]
        if row.get("instrument_id") == "NIFTY:50:TRI":
            dates.add(date.fromisoformat(row["observed_at"][:10]))
    sessions = tuple(sorted(dates))
    config = BacktestConfig(sessions[0], sessions[-1],
        tuple(f"NSEEQ:{symbol}" for symbol in ("RELIANCE", "TCS", "HDFCBANK", "ITC", "LT", "BHARTIARTL", "MARUTI", "SUNPHARMA", "ICICIBANK", "INFY", "PAYTM")),
        sessions)
    result = evaluate_historical_readiness(data_root=data_root, config=config)
    checks = {row.name: row for row in result.checks}
    assert result.status == "BLOCKED"
    assert checks["dataset_hashes_and_provenance"].status == "PASS"
    assert checks["point_in_time_common_sessions_and_tri"].status == "PASS"
    assert checks["point_in_time_common_sessions_and_tri"].evidence["eligible_common_sessions"] >= 504
    assert checks["nse_nifty_intended_use_rights"].status == "BLOCKED"
    assert checks["corporate_action_eligibility"].status == "BLOCKED"
    assert checks["universe_scope"].status == "RESTRICTED"
    assert "ITC Hotels" in checks["corporate_action_eligibility"].reason
    forged = evaluate_historical_readiness(data_root=data_root, config=config,
        corporate_action_coverage=ActionCoverage(True, True, True, True))
    assert forged.status == "BLOCKED"
    assert "exceeds supplied sourced coverage" in next(row.reason for row in forged.checks
        if row.name == "corporate_action_eligibility")
    agreement = tmp_path / "rights-test-agreement.txt"
    agreement.write_text("fixture only; not a source licence", encoding="utf-8")
    review = tmp_path / "rights-test-review.json"
    review.write_text(json.dumps({"review_status": "VERIFIED", "reviewed_by": "test reviewer",
        "reviewed_at": "2026-12-05T12:00:00+05:30", "permitted_sources": ["NSE", "Nifty Indices"],
        "permitted_uses": ["historical_backtesting"], "coverage_start": sessions[0].isoformat(),
        "coverage_end": sessions[-1].isoformat(), "agreement_file": agreement.name,
        "agreement_sha256": sha256(agreement.read_bytes()).hexdigest()}), encoding="utf-8")
    reviewed = evaluate_historical_readiness(data_root=data_root, config=config,
        data_rights_evidence=review, data_rights_review_confirmed=True, total_return_required=False)
    rights_check = next(row for row in reviewed.checks if row.name == "nse_nifty_intended_use_rights")
    assert rights_check.status == "PASS"
    assert reviewed.status == "BLOCKED"  # the test agreement does not cure any actual run blockers


def test_historical_runner_fails_closed_without_final_readiness(tmp_path):
    from atlas.market_data.models import ObservationKind
    runner, rows, instruments, _ = setup(data_kind=ObservationKind.HISTORICAL, data_rights=True,
        artifact_root=tmp_path / "blocked")
    with_execution(runner, rows, instruments)
    artifact = runner.run()
    assert artifact.result.status == "BLOCKED"
    assert any("readiness assessment is missing" in reason for reason in artifact.reasons)
    assert len(artifact.ledger_events) == 1  # funding only; no historical simulation events

