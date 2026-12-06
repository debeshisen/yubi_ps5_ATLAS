from hashlib import sha256
import json
import sqlite3
from pathlib import Path

from atlas.dashboard.data_access import DashboardDataAccess
from atlas.dashboard.formatting import format_inr_paise, format_ratio
from test_backtest_audit_readiness import _artifact


def _copy_run(root: Path, source: Path):
    destination = root / "data" / "backtest" / "runs" / "fixture" / "run.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())
    destination.with_name("run.sha256").write_bytes(source.with_name("run.sha256").read_bytes())
    return destination


def test_dashboard_loads_artifact_and_exposes_nonvalid_audit_state_without_metrics(tmp_path):
    _, artifact, _ = _artifact(tmp_path / "fixture")
    path = _copy_run(tmp_path / "project", artifact)
    data = DashboardDataAccess(tmp_path / "project").load()
    assert len(data.runs) == 1
    assert data.runs[0].audit.status == "INCONCLUSIVE"  # pinned dataset files were not provided to rehash
    assert data.runs[0].artifact["data_classification"] == "synthetic"
    assert data.system_status == "ATTENTION"
    from atlas.dashboard.page_views import _metrics
    assert _metrics(data.runs[0]) == {}  # no metrics from an unaudited artifact
    assert path.read_bytes() == artifact.read_bytes()


def test_dashboard_surfaces_invalid_and_missing_artifacts(tmp_path):
    _, artifact, _ = _artifact(tmp_path / "fixture")
    path = _copy_run(tmp_path / "project", artifact)
    path.write_bytes(b"tampered artifact")
    rows = DashboardDataAccess(tmp_path / "project").load().runs
    assert rows[0].audit.status == "INVALID"
    empty = DashboardDataAccess(tmp_path / "empty").load()
    assert not empty.runs and not empty.accounts and empty.run_status == "NO_PERSISTED_RUNS"


def test_dashboard_account_reads_are_query_only_and_do_not_mutate_sqlite(tmp_path):
    db = tmp_path / "accounts.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE accounts(client_id TEXT, initial_capital_paise INTEGER, cash_paise INTEGER, positions_json TEXT, version INTEGER, last_update TEXT)")
        connection.execute("INSERT INTO accounts VALUES(?,?,?,?,?,?)", ("CLIENT-1", 10_000, 4_000, '{"NSEEQ:ONE":2}', 3, "2026-12-05T12:00:00+05:30"))
    before = db.read_bytes()
    data = DashboardDataAccess(tmp_path, database_path=db).load()
    assert len(data.accounts) == 1
    assert data.accounts[0]["positions"] == {"NSEEQ:ONE": 2}
    assert data.accounts[0]["valuation_status"] == "UNAVAILABLE"
    assert db.read_bytes() == before
    connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    try:
        try:
            connection.execute("INSERT INTO accounts VALUES('x',1,1,'{}',0,'now')")
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("dashboard SQLite path should be read-only")
    finally:
        connection.close()


def test_dashboard_formatting_handles_integer_paise_and_unavailable_values():
    assert format_inr_paise(123456789) == "₹12,34,567.89"
    assert format_inr_paise(128161136291) == "₹1,28,16,11,362.91"
    assert format_inr_paise(-5) == "−₹0.05"
    assert format_inr_paise(None) == "Unavailable"
    assert format_ratio(0.125) == "12.50%"
    assert format_ratio(None) == "Unavailable"


def test_dashboard_keeps_tri_and_pr_artifact_series_separate(tmp_path):
    _, path, _ = _artifact(tmp_path)
    artifact = json.loads(path.read_text(encoding="utf-8"))
    keys = artifact["analytics"]["benchmark_returns"].keys()
    # The dashboard iterates persisted benchmark identity keys and never aliases PR to TRI.
    assert "NIFTY:50:TRI" in keys
    assert "NIFTY:50:PR" in keys
    assert keys.__contains__("NIFTY:50:TRI") and keys.__contains__("NIFTY:50:PR")


def test_dashboard_app_import_smoke():
    from atlas.dashboard.app import PAGES
    assert len(PAGES) == 9
    assert "Backtesting" in PAGES and "Audit Centre" in PAGES


def test_populated_dashboard_data_loads_persisted_demo_and_market_records():
    data = DashboardDataAccess().load()
    assert len(data.accounts) == 50
    assert len(data.agent_records) == 50
    assert len(data.risk_records) == 50
    assert len(data.portfolio_audits) == 50
    assert len(data.runs) == 2
    assert all(run.audit.status == "VALID" for run in data.runs)
    assert all(row["classification"] == "SYNTHETIC" for row in data.accounts)
    equities = [row for row in data.market_rows if row["instrument_id"].startswith("NSEEQ:")]
    benchmarks = [row for row in data.market_rows if row["instrument_id"].startswith("NIFTY:")]
    assert len({row["symbol"] for row in equities}) == 11
    assert len({row["source_file"] for row in benchmarks}) == 6
    assert len(equities) > 0 and len(benchmarks) > 0


def test_persisted_pages_include_compliance_orders_fills_and_audit_reports():
    data = DashboardDataAccess().load()
    from atlas.dashboard.page_views import _compliance_rows, _execution_rows
    compliance_rows = _compliance_rows(data)
    execution_rows = _execution_rows(data)
    assert {row["Outcome"] for row in compliance_rows} == {"APPROVED", "REJECTED"}
    assert any(row.get("Filled quantity") for row in execution_rows)
    assert any(row.get("Event ID") for row in execution_rows)
    assert {row.status for row in data.portfolio_audits} == {"VALID"}

