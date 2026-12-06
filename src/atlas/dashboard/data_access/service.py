"""Read-only data access to persisted ATLAS demo, market and run records."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from atlas.backtest.audit import BacktestAuditor
from atlas.backtest.artifacts import RunArtifactStore


@dataclass(frozen=True)
class DashboardRun:
    run_id: str
    path: Path
    artifact: dict[str, Any]
    audit: Any
    artifact_sha256: str


@dataclass(frozen=True)
class DashboardData:
    runs: tuple[DashboardRun, ...]
    accounts: tuple[dict[str, Any], ...]
    instruments: tuple[dict[str, Any], ...]
    datasets: tuple[dict[str, Any], ...]
    agent_records: tuple[dict[str, Any], ...]
    risk_records: tuple[dict[str, Any], ...]
    portfolio_audits: tuple[Any, ...]
    market_rows: tuple[dict[str, Any], ...]
    ledger_events: tuple[dict[str, Any], ...]
    account_marks: dict[str, dict[str, Any]]
    demo_manifest: dict[str, Any]
    database_status: str
    run_status: str
    system_status: str


class DashboardDataAccess:
    """Loads persisted data only; account SQLite access is query-only."""

    def __init__(self, project_root: str | Path | None = None, *, database_path: str | Path | None = None):
        self.root = Path(project_root or Path(__file__).resolve().parents[4]).resolve()
        demo_db = self.root / "data" / "dashboard_demo" / "accounts.sqlite3"
        configured = database_path or os.environ.get("ATLAS_DB_PATH")
        self.database_path = Path(configured).resolve() if configured else demo_db

    @property
    def demo_root(self) -> Path:
        return self.root / "data" / "dashboard_demo"

    def load(self) -> DashboardData:
        instruments = self._instruments()
        runs = self._runs()
        mandates = {row.get("client_id"): row for row in self._jsonl(self.demo_root / "client_mandates.jsonl")}
        marks = self._marks()
        accounts, db_status = self._accounts(marks, mandates)
        ledger_events = self._ledger_events()
        agent_records = self._jsonl(self.demo_root / "agent_records.jsonl")
        risk_records = self._jsonl(self.demo_root / "risk_records.jsonl")
        datasets = self._datasets()
        market_rows = self._market_rows()
        audits = self._portfolio_audits(instruments) if accounts else ()
        manifest_path = self.demo_root / "seed_manifest.json"
        try:
            demo_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            demo_manifest = {"status": "INVALID", "reason": "synthetic demo manifest is unreadable"}
        run_status = "AVAILABLE" if runs else "NO_PERSISTED_RUNS"
        has_issues = (any(row.audit.status != "VALID" for row in runs)
                      or any(getattr(row, "status", "") == "INVALID" for row in audits)
                      or any(row.get("status") == "BLOCKED" for row in datasets))
        system = "ATTENTION" if has_issues else "READY"
        if not runs and not accounts and not market_rows:
            system = "NO_PERSISTED_PORTFOLIOS_OR_RUNS"
        return DashboardData(runs, accounts, instruments, datasets, agent_records, risk_records,
            audits, market_rows, ledger_events, marks, demo_manifest, db_status, run_status, system)

    @staticmethod
    def _jsonl(path: Path) -> tuple[dict[str, Any], ...]:
        if not path.is_file():
            return ()
        rows = []
        with path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                    if isinstance(value, dict):
                        rows.append(value)
                except json.JSONDecodeError as exc:
                    rows.append({"_load_error": f"{path.name}:{line_number}: {exc}"})
        return tuple(rows)

    def _marks(self) -> dict[str, dict[str, Any]]:
        path = self.demo_root / "market_marks.json"
        if not path.is_file():
            return {}
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc.get("classification") != "SYNTHETIC" or not isinstance(doc.get("marks"), dict):
                return {}
            return doc["marks"]
        except (OSError, json.JSONDecodeError, TypeError):
            return {}

    def _runs(self) -> tuple[DashboardRun, ...]:
        roots = (self.demo_root / "runs", self.root / "data" / "backtest" / "runs")
        paths = sorted({path.resolve() for root in roots if root.is_dir() for path in root.glob("*/run.json")})
        if not paths:
            return ()
        auditor = BacktestAuditor()
        fixture = self.demo_root / "synthetic_backtest_bars.jsonl"
        found = []
        for path in paths:
            try:
                artifact, digest = RunArtifactStore.read_verified(path)
                run_id = artifact.get("run", {}).get("run_id", path.parent.name)
                config = (artifact.get("manifest") or {}).get("config") or {}
                hashes = config.get("data_hashes") or {}
                dataset_files = {key: fixture for key in hashes
                    if key == "dashboard-synthetic-fixture-bars" and fixture.is_file()}
                audit = auditor.audit(path, dataset_files=dataset_files)
                found.append(DashboardRun(str(run_id), path, artifact, audit, digest))
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                from atlas.backtest.audit import BacktestAuditReport, AuditFinding
                audit = BacktestAuditReport("INVALID", None,
                    (AuditFinding("ARTIFACT_READ", "INVALID", str(exc)),), 0, None)
                found.append(DashboardRun(path.parent.name, path, {}, audit, ""))
        return tuple(sorted(found, key=lambda row: (
            max((item.get("session_date", "") for item in row.artifact.get("ledger_events", [])), default=""),
            row.run_id)))

    def _accounts(self, marks: dict[str, dict[str, Any]], mandates: dict[str, dict[str, Any]]):
        path = self.database_path
        if not path.is_file():
            return (), f"NOT_CONFIGURED ({path})"
        uri = "file:" + quote(str(path).replace("\\", "/"), safe="/:") + "?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True, timeout=2) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only=ON")
                rows = connection.execute("SELECT client_id, initial_capital_paise, cash_paise, positions_json, version, last_update FROM accounts ORDER BY client_id").fetchall()
            accounts = []
            for row in rows:
                try:
                    positions = json.loads(row["positions_json"])
                    if not isinstance(positions, dict):
                        raise ValueError("positions_json must be an object")
                except (json.JSONDecodeError, ValueError, TypeError):
                    positions = {}
                value = 0
                marks_complete = True
                for iid, quantity in positions.items():
                    mark = marks.get(iid)
                    if not mark or not isinstance(quantity, int):
                        marks_complete = False
                        break
                    value += int(quantity) * int(mark["value_paise"])
                nav = int(row["cash_paise"]) + value if marks_complete else None
                accounts.append({"client_id": row["client_id"], "initial_capital_paise": row["initial_capital_paise"],
                    "cash_paise": row["cash_paise"], "positions": positions, "version": row["version"],
                    "last_update": row["last_update"], "market_value_paise": value if marks_complete else None,
                    "nav_paise": nav, "cash_allocation": int(row["cash_paise"]) / nav if nav else None,
                    "valuation_status": "AVAILABLE" if marks_complete else "UNAVAILABLE",
                    "classification": "SYNTHETIC" if marks and marks_complete else "UNKNOWN",
                    "valuation_timestamp": next(iter(marks.values())).get("observed_at") if marks and marks_complete else None,
                    "mandate": mandates.get(row["client_id"])})
            return tuple(accounts), f"READ_ONLY ({len(accounts)} accounts)"
        except sqlite3.Error as exc:
            return (), f"UNAVAILABLE ({type(exc).__name__}: {exc})"

    def _ledger_events(self) -> tuple[dict[str, Any], ...]:
        """Read the persisted demo ledger in query-only mode for transaction detail."""
        path = self.database_path
        if not path.is_file():
            return ()
        uri = "file:" + quote(str(path).replace("\\", "/"), safe="/:") + "?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True, timeout=2) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only=ON")
                rows = connection.execute("SELECT * FROM ledger_events ORDER BY client_id, client_seq").fetchall()
            output = []
            for row in rows:
                item = dict(row)
                try:
                    item["payload"] = json.loads(item.pop("payload_json"))
                except (json.JSONDecodeError, TypeError):
                    item["payload"] = {"_load_error": "Malformed persisted ledger payload"}
                item["classification"] = "SYNTHETIC"
                output.append(item)
            return tuple(output)
        except sqlite3.Error:
            return ()

    def _portfolio_audits(self, instruments):
        if not self.database_path.is_file():
            return ()
        from atlas.audit import PortfolioAuditor
        try:
            from atlas.config import load_settings
            from atlas.clients import instruments_from_settings
            settings = load_settings(self.root / "config" / "settings.yaml")
            definitions = instruments_from_settings(settings)
            return PortfolioAuditor(str(self.database_path)).audit_all(instruments={
                row.instrument_id: row for row in definitions if row.provenance == "synthetic_definition"})
        except (OSError, ValueError, TypeError, KeyError):
            return PortfolioAuditor(str(self.database_path)).audit_all(instruments={})

    def _instruments(self) -> tuple[dict[str, Any], ...]:
        path = self.root / "config" / "settings.yaml"
        try:
            from atlas.config import load_settings
            from atlas.clients import instruments_from_settings
            settings = load_settings(path)
            return tuple({"instrument_id": row.instrument_id, "display_name": row.issuer,
                "asset_class": row.asset_class, "currency": row.currency, "unit": row.market_unit or "paise_per_unit",
                "sector": row.sector, "issuer": row.issuer, "liquidity_class": row.liquidity_class,
                "provenance": row.provenance} for row in instruments_from_settings(settings))
        except (OSError, ValueError, TypeError, KeyError):
            return ()

    def _market_rows(self) -> tuple[dict[str, Any], ...]:
        paths = sorted((self.root / "data" / "processed" / "equities").glob("securitywise-*.jsonl"))
        benchmark_file = self.root / "data" / "processed" / "benchmarks" / "history.jsonl"
        if benchmark_file.is_file():
            paths.append(benchmark_file)
        symbols = {"RELIANCE", "TCS", "HDFCBANK", "ITC", "LT", "BHARTIARTL", "MARUTI",
                   "SUNPHARMA", "ICICIBANK", "INFY", "PAYTM"}
        rows = []
        for path in paths:
            for item in self._jsonl(path):
                obs = item.get("observation", {})
                iid = obs.get("instrument_id", "")
                provenance = obs.get("provenance", {})
                source_file = provenance.get("source_file", provenance.get("original_filename", path.name))
                symbol = provenance.get("symbol") or (iid.partition(":")[2] if iid.startswith("NSEEQ:") else "")
                if iid.startswith("NSEEQ:") and symbol not in symbols:
                    continue
                try:
                    value = Decimal(str(obs.get("value")))
                    observed = obs.get("observed_at", "")
                    rows.append({"instrument_id": iid, "symbol": symbol or ("Nifty 50 " + provenance.get("return_type", "").upper()
                        if iid.startswith("NIFTY:") else iid), "session_date": observed[:10],
                        "observed_at": observed, "available_at": obs.get("available_at"),
                        "value": str(obs.get("value")), "chart_value": float(value),
                        "currency": obs.get("currency"), "unit": obs.get("unit"),
                        "classification": obs.get("kind", "unknown").upper(), "source": obs.get("source"),
                        "source_file": source_file, "source_sha256": provenance.get("sha256"),
                        "quality_flags": ", ".join(item.get("quality_flags", [])),
                        "provenance": provenance, "series_type": provenance.get("return_type", "equity")})
                except (ValueError, TypeError):
                    rows.append({"instrument_id": iid, "symbol": symbol or iid, "session_date": obs.get("observed_at", "")[:10],
                        "classification": obs.get("kind", "unknown").upper(), "source_file": source_file,
                        "quality_flags": "INVALID_VALUE", "provenance": provenance})
        return tuple(sorted(rows, key=lambda row: (row.get("instrument_id", ""), row.get("session_date", ""), row.get("source_file", ""))))

    def _datasets(self) -> tuple[dict[str, Any], ...]:
        manifest_dir = self.root / "data" / "manifests"
        if not manifest_dir.is_dir():
            return ()
        reports = []
        for path in sorted(manifest_dir.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    continue
                actual = record.get("sha256")
                original = record.get("original_filename")
                raw_path = next((self.root / "data" / folder / original for folder in
                    ("raw/nse_equity", "raw/nse", "raw/nifty", "raw/amfi", "raw/rbi")
                    if original and (self.root / "data" / folder / original).is_file()), None)
                raw_verified = bool(raw_path and actual and sha256(raw_path.read_bytes()).hexdigest() == actual)
                processed_rel = record.get("processed_file")
                processed_path = self.root / "data" / processed_rel if processed_rel else None
                processed_hash = record.get("processed_sha256")
                processed_verified = bool(processed_path and processed_path.is_file() and processed_hash
                    and sha256(processed_path.read_bytes()).hexdigest() == processed_hash)
                verified = raw_verified and (processed_rel is None or processed_verified)
                reports.append({"manifest": path.name, "dataset": record.get("dataset", "unknown"),
                    "source": record.get("source", record.get("source_url", "not recorded")),
                    "original_filename": original or "not recorded", "sha256": actual or "not recorded",
                    "processed_sha256": processed_hash or "not recorded",
                    "record_count": record.get("record_count", record.get("processed_total_records", "not recorded")),
                    "coverage_start": record.get("coverage_start", "not recorded"),
                    "coverage_end": record.get("coverage_end", "not recorded"),
                    "status": "PASS" if verified else "BLOCKED",
                    "reason": "raw and processed file hashes match manifest" if verified else
                        "raw or processed file missing or hash mismatch"})
            except (OSError, json.JSONDecodeError, TypeError):
                reports.append({"manifest": path.name, "dataset": "unknown", "source": "unknown",
                    "original_filename": "unknown", "sha256": "unknown", "processed_sha256": "unknown",
                    "record_count": "unknown", "coverage_start": "unknown", "coverage_end": "unknown", "status": "BLOCKED",
                    "reason": "manifest is malformed or unreadable"})
        return tuple(reports)
