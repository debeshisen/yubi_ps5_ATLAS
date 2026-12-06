"""Create a durable, explicitly synthetic ATLAS dashboard demonstration.

The generated client ledger, agent reports, risk reports and historical-run
artifacts are kept under ``data/dashboard_demo`` and never touch the Phase 5
authoritative account database or downloaded market data.
"""
from __future__ import annotations

from dataclasses import asdict, fields, is_dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from atlas.agents.orchestrator import AgentOrchestrator
from atlas.audit import PortfolioAuditor
from atlas.backtest import (
    ActionCoverage, BacktestAnalyticsConfig, BacktestConfig, BacktestRun,
    HistoricalBacktestRunner, InMemoryExecutionOpenProvider,
    RunArtifactStore,
)
from atlas.backtest.accounting import BacktestLedger
from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.config import load_settings
from atlas.execution.broker import BrokerSimulator
from atlas.execution.repository import StateRepository
from atlas.execution.service import ExecutionService
from atlas.market_data.bars import OHLCBar
from atlas.market_data.bars import InMemoryMarketBarProvider
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.store import InMemoryMarketDataStore
from atlas.market_data.synthetic import SyntheticMarketDataProvider
from atlas.models import PortfolioSnapshot, Proposal
from atlas.risk import RiskAnalytics
from atlas.risk import RiskMonitor
from atlas.cli import _size_demo_orders, load_risk_rules

IST = ZoneInfo("Asia/Kolkata")
AS_OF = datetime(2026, 12, 5, 16, 0, tzinfo=IST)
DEMO_VERSION = "dashboard-synthetic-demo-v1"


def _plain(value: Any):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if hasattr(value, "items"):
        return {str(key): _plain(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_plain(item) for item in value]
    return str(value)


def _json_line(value: Any) -> str:
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _provenance_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups = {}

    for row in rows:
        if not isinstance(row, dict):
            continue

        source = row.get("source")
        classification = row.get("classification")
        instrument_id = row.get("instrument_id")

        key = (
            json.dumps(source, sort_keys=True, default=str),
            json.dumps(classification, sort_keys=True, default=str),
            json.dumps(instrument_id, sort_keys=True, default=str)
        )

        value = groups.setdefault(key, {
            "source": source,
            "classification": classification,
            "instrument_id": instrument_id,
            "observations": 0,
            "first_available_at": None,
            "last_available_at": None
        })

        value["observations"] += 1

        timestamp = row.get("available_at")

        if timestamp:
            value["first_available_at"] = (
                timestamp if value["first_available_at"] is None
                else min(value["first_available_at"], timestamp)
            )

            value["last_available_at"] = (
                timestamp if value["last_available_at"] is None
                else max(value["last_available_at"], timestamp)
            )

    return list(groups.values())

def _compact_risk_report(report: Any, alerts: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    compact_report = _plain(report)
    for metric in compact_report.get("metrics", {}).values():
        provenance = metric.pop("provenance", [])
        metric["provenance_summary"] = _provenance_summary(provenance)
    compact_alerts = _plain(alerts)
    for alert in compact_alerts:
        alert["data_provenance_summary"] = _provenance_summary(alert.pop("data_provenance", []))
    return compact_report, compact_alerts


def _sessions(start: date, count: int) -> tuple[date, ...]:
    """Explicit demo-only weekday schedule, not an NSE calendar assertion."""
    days = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return tuple(days)


def _market_sessions() -> tuple[datetime, ...]:
    days = _sessions(date(2026, 10, 1), 48)
    return tuple(datetime.combine(day, time(9, 0), IST) for day in days)


def _write_jsonl(path: Path, rows) -> None:
    path.write_text("".join(_json_line(row) + "\n" for row in rows), encoding="utf-8", newline="\n")


def _build_account_demo(stage: Path, settings_path: Path) -> dict[str, Any]:
    settings = replace(load_settings(settings_path), synthetic_client_count=50)
    mandates = generate_client_mandates(settings)[:50]
    instruments = instruments_from_settings(settings)
    instrument_map = {item.instrument_id: item for item in instruments}
    generated = SyntheticMarketDataProvider(instruments, seed=settings.seed).generate(_market_sessions())
    visible = tuple(row for row in generated.observations
                    if row.available_at is not None and row.available_at <= AS_OF)
    latest: dict[str, MarketObservation] = {}
    for row in visible:
        if row.instrument_id not in latest or latest[row.instrument_id].observed_at < row.observed_at:
            latest[row.instrument_id] = row
    provider = InMemoryMarketDataStore(tuple(latest.values()), instrument_map)
    rules = load_compliance_rules(settings_path.parent / "compliance_rules.yaml")
    service_db = stage / "accounts.sqlite3"
    repository = StateRepository(service_db)
    service = ExecutionService(repository, ComplianceEngine(rules), BrokerSimulator(instrument_map, rules.cost_model))
    risk_rules = load_risk_rules(settings_path.parent / "risk_rules.yaml")
    orchestrator = AgentOrchestrator()
    agent_rows = []
    risk_rows = []
    mandates_rows = []

    for index, mandate in enumerate(mandates):
        funded_at = AS_OF - timedelta(days=1)
        service.open_account(mandate, timestamp=funded_at)
        snapshot = PortfolioSnapshot(mandate.client_id, 0, mandate.initial_investment_paise, {}, funded_at)
        report = orchestrator.propose(mandate, snapshot, instruments, provider, as_of=AS_OF)
        # Use the existing demo sizing policy to keep the synthetic orders inside
        # the client's configured cash reserve after educational costs.
        raw_orders = _size_demo_orders(report.proposed_orders.orders, mandate, snapshot, latest, instrument_map)
        execution_json = None
        proposal_json = None
        if raw_orders:
            orders = tuple(replace(order, order_id=order.order_id or
                f"dashboard-{index+1:02d}-{order.instrument_id}") for order in raw_orders)
            rationale = "; ".join(report.proposed_orders.reasons) or "Seeded synthetic dashboard demonstration proposal."
            proposal = Proposal(mandate.client_id, snapshot.version, AS_OF, orders,
                "atlas.dashboard.synthetic-demo", rationale,
                f"{DEMO_VERSION}-{mandate.client_id}-seed-{settings.seed}")
            outcome = service.execute(mandate, proposal, instruments, tuple(latest.values()), trading_session=252)
            proposal_json = _plain(proposal)
            execution_json = _plain(outcome)
        else:
            execution_json = {"status": "NO_ORDERS", "reasons": [
                "The real deterministic rebalancer produced no threshold-crossing orders."]}
        after = service.current_snapshot(mandate.client_id)
        agent_rows.append({"demo_version": DEMO_VERSION, "classification": "SYNTHETIC",
            "seed": settings.seed, "client_id": mandate.client_id, "decision_timestamp": AS_OF.isoformat(),
            "mandate": _plain(mandate), "portfolio_before": _plain(snapshot), "portfolio_after": _plain(after),
            "proposal_report": _plain(report), "proposal": proposal_json, "execution": execution_json,
            "source": generated.source, "market_provenance": _plain(tuple(latest.values()))})
        # Account cash is not executed turnover. Keep turnover unavailable unless
        # an authoritative turnover value is explicitly supplied.
        risk = RiskAnalytics().analyze(mandate.client_id, after, instrument_map, visible, as_of=AS_OF)
        alerts = RiskMonitor(risk_rules).evaluate(risk, as_of=AS_OF)
        risk_report, alert_rows = _compact_risk_report(risk, alerts)
        risk_rows.append({"client_id": mandate.client_id, "classification": "SYNTHETIC",
            "report": risk_report, "alerts": alert_rows})
        mandates_rows.append(_plain(mandate))

    auditor = PortfolioAuditor(str(service_db))
    audits = auditor.audit_all(instruments=instrument_map, audit_timestamp=AS_OF)
    _write_jsonl(stage / "agent_records.jsonl", agent_rows)
    _write_jsonl(stage / "risk_records.jsonl", risk_rows)
    _write_jsonl(stage / "client_mandates.jsonl", mandates_rows)
    _write_jsonl(stage / "audit_records.jsonl", audits)
    marks = {iid: {"instrument_id": iid, "value_paise": row.value,
        "currency": row.currency, "unit": row.unit, "source": row.source,
        "classification": row.kind.value, "observed_at": row.observed_at.isoformat(),
        "available_at": row.available_at.isoformat() if row.available_at else None,
        "provenance": dict(row.provenance)} for iid, row in latest.items()}
    (stage / "market_marks.json").write_text(_json_line({"classification": "SYNTHETIC", "seed": settings.seed,
        "as_of": AS_OF.isoformat(), "marks": marks}), encoding="utf-8")
    return {"clients": len(mandates), "agents": len(agent_rows), "risk_reports": len(risk_rows),
        "account_audits": len(audits), "audit_statuses": {key: sum(row.status == key for row in audits)
            for key in sorted({row.status for row in audits})}, "database": service_db.name,
        "market_observations": len(visible), "as_of": AS_OF.isoformat(), "seed": settings.seed}


def _build_backtest_runs(stage: Path, settings_path: Path, *, seeds=(4205, 7319)) -> dict[str, Any]:
    settings = load_settings(settings_path)
    instruments = instruments_from_settings(settings)
    instrument_map = {row.instrument_id: row for row in instruments}
    session_dates = _sessions(date(2026, 9, 1), 65)
    start_index = 10  # ten persisted synthetic liquidity warm-up sessions
    run_sessions = session_dates[start_index:]
    config_rules = load_compliance_rules(settings_path.parent / "compliance_rules.yaml")
    all_bar_records: list[dict[str, Any]] = []
    generated_by_seed = {}
    for seed in seeds:
        timestamps = tuple(datetime.combine(day, time(9, 0), IST) for day in session_dates)
        generated = SyntheticMarketDataProvider(instruments, seed=seed).generate(timestamps)
        by_instrument: dict[str, list[MarketObservation]] = {iid: [] for iid in instrument_map}
        for row in generated.observations:
            by_instrument[row.instrument_id].append(row)
        bars = []
        for iid, rows in by_instrument.items():
            previous = None
            for obs in rows:
                close = int(obs.value)
                open_paise = close if previous is None else previous
                spread = max(1, close // 100)
                high = max(open_paise, close) + spread
                low = max(1, min(open_paise, close) - spread)
                bar = OHLCBar(iid, obs.observed_at.astimezone(IST).date(), open_paise, high, low, close,
                    5_000_000, 25_000, 3_500_000, datetime.combine(obs.observed_at.date(), time(15, 30), IST),
                    obs.available_at, "INR", "paise_per_unit", generated.source,
                    {**dict(obs.provenance), "synthetic_ohlc_assumption": "open=prior generated close; deterministic 1% range",
                     "data_classification": "synthetic"},
                    sha256(f"{seed}:{iid}:{obs.observed_at.date()}".encode()).hexdigest(),
                    frozenset({QualityFlag.SYNTHETIC}), ObservationKind.SYNTHETIC)
                bars.append(bar)
                all_bar_records.append({"seed": seed, "bar": _plain(bar)})
                previous = close
        calendars = {iid: session_dates for iid in instrument_map}
        provider = InMemoryMarketBarProvider(bars, instrument_map, calendars)
        open_provider = InMemoryExecutionOpenProvider(bars, instrument_map, calendars)
        generated_by_seed[seed] = (provider, open_provider, calendars)

    # One immutable, hashed local synthetic fixture manifest supports auditor
    # rehashing for each demo run. It is neither raw nor historical market data.
    fixture_path = stage / "synthetic_backtest_bars.jsonl"
    _write_jsonl(fixture_path, all_bar_records)
    fixture_hash = sha256(fixture_path.read_bytes()).hexdigest()
    artifact_root = stage / "runs"
    mandates = generate_client_mandates(settings)[:50]
    selected = [next(item for item in mandates if item.risk_profile == profile)
                for profile in ("Conservative", "Aggressive")]
    artifacts = []
    for idx, (seed, mandate) in enumerate(zip(seeds, selected)):
        provider, open_provider, calendars = generated_by_seed[seed]
        config = BacktestConfig(run_sessions[0], run_sessions[-1], tuple(instrument_map), run_sessions,
            rebalance_every_sessions=10, data_hashes={"dashboard-synthetic-fixture-bars": fixture_hash}, seed=seed,
            availability_assumption_version=f"synthetic-demo-session-close-v1-seed-{seed}",
            cost_model_version=config_rules.cost_model.version if hasattr(config_rules.cost_model, "version") else "educational-cost-v1")
        run = BacktestRun(f"dashboard-synthetic-run-{idx+1}-{mandate.client_id}", mandate, config)
        runner = HistoricalBacktestRunner(run=run, instruments=instruments, bar_provider=provider,
            calendar_sessions_by_instrument=calendars, execution_open_provider=open_provider,
            compliance=ComplianceEngine(config_rules),
            action_coverage=ActionCoverage(True, True, True, True),
            analytics_config=BacktestAnalyticsConfig(0.0, 0.0, 252, 0.95),
            external_cash_flows_paise={},
            artifact_store=RunArtifactStore(artifact_root), liquidity_lookback_sessions=5,
            minimum_liquidity_sessions=3)
        artifact = runner.run()
        artifacts.append({"run_id": artifact.run.run_id, "status": artifact.result.status,
            "classification": artifact.data_classification,
            "sessions": artifact.result.sessions_evaluated, "reason": artifact.reasons})
    (stage / "seed_manifest.json").write_text(_json_line({"version": DEMO_VERSION,
        "classification": "SYNTHETIC", "seed": settings.seed, "account_as_of": AS_OF.isoformat(),
        "backtest_fixtures_sha256": fixture_hash, "backtest_runs": artifacts,
        "ohlc_assumption": "open=prior generated close, 1% deterministic range; demonstration only"}), encoding="utf-8")
    return {"bars": len(all_bar_records), "runs": artifacts, "fixture_sha256": fixture_hash}


def seed_dashboard_demo(project_root: str | Path | None = None, *, settings_path: str | Path | None = None) -> dict[str, Any]:
    root = Path(project_root or Path(__file__).resolve().parents[3]).resolve()
    settings = Path(settings_path or root / "config" / "settings.yaml")
    target = root / "data" / "dashboard_demo"
    if target.exists():
        manifest = target / "seed_manifest.json"
        if manifest.is_file():
            return {"status": "ALREADY_PRESENT", **json.loads(manifest.read_text(encoding="utf-8"))}
        raise FileExistsError(f"refusing to overwrite existing dashboard demo directory: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".dashboard-demo-staging-", dir=target.parent))
    try:
        account_result = _build_account_demo(stage, settings)
        backtest_result = _build_backtest_runs(stage, settings)
        os.replace(stage, target)
        return {"status": "CREATED", **account_result, **backtest_result, "path": str(target)}
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def main() -> None:
    result = seed_dashboard_demo()
    print(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
