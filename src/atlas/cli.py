"""Minimal runnable Phase 1 command line entry point."""

import argparse
import logging
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.config import load_settings
from atlas.logging_config import configure_logging
from atlas.agents.orchestrator import AgentOrchestrator
from atlas.market_data.store import InMemoryMarketDataStore
from atlas.market_data.synthetic import SyntheticMarketDataProvider
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import PortfolioSnapshot
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.execution.repository import StateRepository
from atlas.execution.service import ExecutionService
from atlas.execution.broker import BrokerSimulator
from atlas.models import Order, Proposal
from atlas.risk import RiskAnalytics, RiskMonitor, RiskRule, RiskRules
from atlas.audit import PortfolioAuditor
import sqlite3

LOG = logging.getLogger("atlas")
DEFAULT_SIMULATION_AS_OF = datetime(2030, 1, 31, 16, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def _parse_as_of(value: str) -> datetime:
    try:
        parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--as-of must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("--as-of must include a timezone offset")
    return parsed


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ATLAS foundation checks, data utilities and demonstrations")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[2] / "config" / "settings.yaml")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--agents-demo", action="store_true", help="run proposal-only agents on explicitly synthetic observations")
    parser.add_argument("--as-of", type=_parse_as_of, help="timezone-aware ISO-8601 decision timestamp for --agents-demo (default: 2030-01-31T16:00:00+05:30)")
    parser.add_argument("--execution-demo", action="store_true", help="run an isolated synthetic proposal through compliance and simulated fills")
    parser.add_argument("--risk-demo", action="store_true", help="print a provenance-labelled synthetic portfolio risk report and alerts")
    parser.add_argument("--audit-demo", action="store_true", help="audit a synthetic Phase 5 ledger (use --all-clients for all accounts)")
    parser.add_argument("--all-clients", action="store_true", help="audit every client in the demo database")
    parser.add_argument("--corrupt-ledger-demo", action="store_true", help="corrupt one temporary synthetic ledger row and demonstrate an INVALID audit")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[2]/"data", help="local historical raw/processed data root")
    parser.add_argument("--import-nse", type=Path, help="import an authorized NSE CM-UDiFF CSV or ZIP")
    parser.add_argument("--validate-nse-equity-dir", type=Path, help="validate the exact 11 security-wise files and adjacent Nifty calendars")
    parser.add_argument("--import-nse-equity-dir", type=Path, help="validate and import the exact 11 security-wise files in a directory")
    parser.add_argument("--import-corporate-actions", type=Path, help="import owner-supplied corporate-action CSV with timestamps and evidence URLs")
    parser.add_argument("--import-nifty", type=Path, help="import an authorized Nifty index history CSV")
    parser.add_argument("--nifty-return-type", choices=("price_return","total_return"), default="price_return")
    parser.add_argument("--import-amfi", type=Path, help="import an AMFI NAV text report")
    parser.add_argument("--import-rbi", type=Path, help="import an official RBI DBIE CSV export")
    parser.add_argument("--rbi-series-id", help="required RBI series identifier")
    parser.add_argument("--rbi-unit", help="required RBI value unit")
    parser.add_argument("--rbi-frequency", help="required RBI series frequency")
    parser.add_argument("--rbi-currency", choices=("DATA","INR"), default="DATA")
    parser.add_argument("--trading-calendar", type=Path, help="owner-supplied exchange session CSV used for gap checks")
    parser.add_argument("--license-note", default=None, help="record the source access/license terms for this local import")
    parser.add_argument("--validate-historical-data", action="store_true", help="validate normalized historical observations")
    parser.add_argument("--data-report", action="store_true", help="show local historical dataset coverage and provenance")
    parser.add_argument("--instrument-eligibility", action="store_true", help="show instruments with at least 504 observed sessions")
    args = parser.parse_args()
    configure_logging(args.log_level)
    data_actions=(args.import_nse,args.validate_nse_equity_dir,args.import_nse_equity_dir,args.import_corporate_actions,args.import_nifty,args.import_amfi,args.import_rbi,args.validate_historical_data,args.data_report,args.instrument_eligibility)
    if any(data_actions):
        import json
        from atlas.market_data.historical import HistoricalFileProvider, import_amfi_nav, import_nifty_csv, import_nse_udiff, import_rbi_csv, import_trading_calendar
        from atlas.market_data.nse_equity import NIFTY_PR, NIFTY_TRI, import_nse_equity_directory, validate_nse_equity_directory, write_quality_report
        from atlas.market_data.corporate_actions import import_action_csv
        from atlas.market_data.validation import validate_observations
        license_note=args.license_note
        if args.import_corporate_actions:
            target=import_action_csv(args.import_corporate_actions,args.data_dir/"corporate_actions"/f"{args.import_corporate_actions.stem}.json")
            print(json.dumps({"corporate_actions":"imported","source_file":args.import_corporate_actions.name,"ledger_file":str(target)},indent=2))
        if args.import_nse:
            calendar=import_trading_calendar(args.trading_calendar) if args.trading_calendar else ()
            result=import_nse_udiff(args.import_nse,data_dir=args.data_dir,expected_sessions=calendar,**({"license_note":license_note} if license_note else {}))
            print(json.dumps({"dataset":result.dataset,"imported":result.observations_imported,"excluded":result.observations_excluded,"sha256":result.sha256,"manifest":result.manifest_file},indent=2))
        if args.validate_nse_equity_dir:
            report=validate_nse_equity_directory(args.validate_nse_equity_dir)
            report_path=write_quality_report(report,Path(__file__).resolve().parents[2]/"notes"/"NSE_EQUITY_DATA_QUALITY.json")
            print(json.dumps({"valid":report["all_passed"],"quality_report":str(report_path),"symbols":{s:{"eq_rows":r["eq_rows"],"date_start":r["date_start"],"date_end":r["date_end"],"nifty_pr_overlap_sessions":r["nifty_pr_overlap_sessions"],"nifty_tri_overlap_sessions":r["nifty_tri_overlap_sessions"],"invalid_eq_rows":len(r["invalid_eq_rows"])} for s,r in report["symbols"].items()}},indent=2))
            if not report["all_passed"]: raise ValueError("NSE security-wise validation failed")
        if args.import_nse_equity_dir:
            report=validate_nse_equity_directory(args.import_nse_equity_dir)
            report_path=write_quality_report(report,Path(__file__).resolve().parents[2]/"notes"/"NSE_EQUITY_DATA_QUALITY.json")
            root=args.import_nse_equity_dir
            benchmark_results=[]
            for name in NIFTY_PR:
                result=import_nifty_csv(root/name,return_type="price_return",data_dir=args.data_dir,**({"license_note":license_note} if license_note else {}))
                benchmark_results.append({"file":name,"type":"PR","imported":result.observations_imported,"manifest":result.manifest_file})
            for name in NIFTY_TRI:
                result=import_nifty_csv(root/name,return_type="total_return",data_dir=args.data_dir,**({"license_note":license_note} if license_note else {}))
                benchmark_results.append({"file":name,"type":"TRI","imported":result.observations_imported,"manifest":result.manifest_file})
            equity_results=import_nse_equity_directory(root,data_dir=args.data_dir)
            print(json.dumps({"quality_report":str(report_path),"nifty_imports":benchmark_results,"equity_imports":[{"dataset":r.dataset,"imported":r.observations_imported,"excluded":r.observations_excluded,"sha256":r.sha256,"manifest":r.manifest_file} for r in equity_results]},indent=2))
        if args.import_nifty:
            result=import_nifty_csv(args.import_nifty,return_type=args.nifty_return_type,data_dir=args.data_dir,**({"license_note":license_note} if license_note else {}))
            print(json.dumps({"dataset":result.dataset,"return_type":args.nifty_return_type,"imported":result.observations_imported,"excluded":result.observations_excluded,"sha256":result.sha256,"manifest":result.manifest_file},indent=2))
        if args.import_amfi:
            result=import_amfi_nav(args.import_amfi,data_dir=args.data_dir,**({"license_note":license_note} if license_note else {}))
            print(json.dumps({"dataset":result.dataset,"imported":result.observations_imported,"excluded":result.observations_excluded,"sha256":result.sha256,"manifest":result.manifest_file},indent=2))
        if args.import_rbi:
            if not all((args.rbi_series_id,args.rbi_unit,args.rbi_frequency)):
                parser.error("--import-rbi requires --rbi-series-id, --rbi-unit, and --rbi-frequency")
            result=import_rbi_csv(args.import_rbi,series_id=args.rbi_series_id,unit=args.rbi_unit,frequency=args.rbi_frequency,currency=args.rbi_currency,data_dir=args.data_dir,**({"license_note":license_note} if license_note else {}))
            print(json.dumps({"dataset":result.dataset,"series_id":args.rbi_series_id,"imported":result.observations_imported,"excluded":result.observations_excluded,"sha256":result.sha256,"manifest":result.manifest_file},indent=2))
        provider=HistoricalFileProvider(args.data_dir)
        if args.validate_historical_data:
            observations=provider.observations(tuple(provider.instruments),as_of=datetime.max.replace(tzinfo=timezone.utc)) if provider.instruments else ()
            report=validate_observations(observations,provider.instruments)
            print(json.dumps({"valid":report.valid,"observations":len(observations),"issues":[{"code":i.code,"message":i.message,"instrument_id":i.instrument_id,"observed_at":i.observed_at.isoformat() if i.observed_at else None} for i in report.issues],"missing_sessions":len(report.missing_sessions),"calendar_check":"not assessed; provide --trading-calendar during NSE import"},indent=2))
            if not report.valid: raise ValueError("historical data validation failed")
        if args.data_report or args.instrument_eligibility:
            report=provider.report()
            if args.instrument_eligibility:
                report={"eligibility_threshold_sessions":504,"instruments":[row for row in report["instruments"] if row["eligible_504_sessions"]],
                    "equity_benchmark_pairs":report["eligible_504_equity_benchmark_pairs"],"nifty_equity_overlap_sessions":report["nifty_equity_overlap_sessions"]}
            else:
                categories={}
                for item in report["instruments"]: categories[item["category"]]=categories.get(item["category"],0)+1
                eligible_instruments=sum(item["eligible_504_sessions"] for item in report["instruments"])
                eligible_pairs=report["eligible_504_equity_benchmark_pairs"]
                report={"historical_records":report["historical_records"],"instrument_count":report["instrument_count"],
                    "instruments_by_category":categories,"datasets":[{key:value for key,value in item.items() if key!="instrument_ids"} for item in report["datasets"]],
                    "eligible_504_session_instruments":eligible_instruments,
                    "eligible_504_equity_benchmark_pairs":eligible_pairs,
                    "nse_universe_instruments":report["nse_universe_instruments"],"nifty_equity_overlap_sessions":report["nifty_equity_overlap_sessions"],
                    "calendar_note":report["calendar_note"]}
            print(json.dumps(report,indent=2,default=str))
        return
    settings = load_settings(args.config)
    clients = generate_client_mandates(settings)
    instruments = instruments_from_settings(settings)
    LOG.info("Loaded %d synthetic mandates and %d Indian-market instrument definitions (seed=%d)", len(clients), len(instruments), settings.seed)
    print(f"ATLAS ready: {len(clients)} synthetic clients, {len(instruments)} instrument definitions.")
    if args.agents_demo:
        as_of = args.as_of or DEFAULT_SIMULATION_AS_OF
        sessions = tuple(as_of - timedelta(days=29-index, hours=8) for index in range(30))
        generated = SyntheticMarketDataProvider(instruments, seed=settings.seed).generate(sessions)
        latest_by_id = {}
        for row in generated.observations:
            if row.available_at is not None and row.available_at <= as_of:
                if row.instrument_id not in latest_by_id or row.observed_at > latest_by_id[row.instrument_id].observed_at:
                    latest_by_id[row.instrument_id] = row
        provider = InMemoryMarketDataStore(tuple(latest_by_id.values()), {item.instrument_id: item for item in instruments})
        mandate = next((client for client in clients if client.risk_profile == "Aggressive"), clients[0])
        cash = mandate.initial_investment_paise
        portfolio = PortfolioSnapshot(mandate.client_id, 0, cash, {}, as_of - timedelta(days=1))
        report = AgentOrchestrator().propose(mandate, portfolio, instruments, provider, as_of=as_of)
        print(f"Proposal report for {report.client_id} at version {report.expected_snapshot_version}; synthetic data={report.used_synthetic_data}; proposed orders={len(report.proposed_orders.orders)}.")
        note=report.proposed_orders.reasons[0] if report.proposed_orders.reasons else "No threshold-crossing orders were recommended."
        print(f"Allocation/rebalance note: {note}")
        sized_orders=_size_demo_orders(report.proposed_orders.orders,mandate,portfolio,latest_by_id,
                                      {item.instrument_id:item for item in instruments})
        orders=tuple(replace(order,order_id=order.order_id or f"agents-{index}-{order.instrument_id}")
                     for index,order in enumerate(sized_orders))
        if orders:
            rationale="; ".join(report.proposed_orders.reasons) or "Deterministic agent rebalance proposal using labelled synthetic observations."
            if sized_orders != report.proposed_orders.orders:
                rationale += " Demo quantities were trimmed to preserve the mandate liquidity floor after configured illustrative costs."
            proposal=Proposal(mandate.client_id,portfolio.version,as_of,orders,"atlas.agents.demo",
                rationale,
                f"agents-demo-{settings.seed}-{as_of.isoformat()}")
            rule_path=Path(__file__).resolve().parents[2]/"config"/"compliance_rules.yaml"
            compliance_rules=load_compliance_rules(rule_path)
            instrument_map={item.instrument_id:item for item in instruments}
            with tempfile.TemporaryDirectory(prefix="atlas-agents-demo-") as temp_dir:
                repository=StateRepository(Path(temp_dir)/"agents-demo.sqlite3")
                service=ExecutionService(repository,ComplianceEngine(compliance_rules),BrokerSimulator(instrument_map,compliance_rules.cost_model))
                service.open_account(mandate,timestamp=portfolio.valuation_timestamp)
                result=service.execute(mandate,proposal,instruments,tuple(latest_by_id.values()),trading_session=30)
                print(f"Agent proposal execution simulation: status={result.status}; fills={len(result.filled_quantities)}; synthetic provenance preserved; reasons={'; '.join(result.reasons) or 'accepted by configured illustrative rules'}.")
                audit=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id,instruments=instrument_map,audit_timestamp=as_of)
                print(f"Agent proposal audit: {audit.status}; findings={len(audit.findings)}.")
        else:
            print("No orders met the configured rebalance threshold; no execution simulation was run.")
    if args.execution_demo:
        as_of = datetime(2025, 1, 31, 16, 0, tzinfo=timezone.utc)
        sessions = tuple(datetime(2025, 1, day, 9, 0, tzinfo=timezone.utc) for day in range(2, 31))
        generated = SyntheticMarketDataProvider(instruments, seed=settings.seed).generate(sessions)
        latest_by_id = {}
        for row in generated.observations:
            if row.available_at and row.available_at <= as_of:
                latest_by_id[row.instrument_id] = row
        provider = InMemoryMarketDataStore(tuple(latest_by_id.values()), {item.instrument_id: item for item in instruments})
        mandate = next(client for client in clients if client.risk_profile == "Conservative")
        portfolio = PortfolioSnapshot(mandate.client_id, 0, mandate.initial_investment_paise, {}, as_of - timedelta(days=1))
        report = AgentOrchestrator().propose(mandate, portfolio, instruments, provider, as_of=as_of)
        # A demonstration proposal buys equal small lots across configured sovereigns
        # and equities, leaving liquidity above the mandate floor after costs.
        order_list = []
        fixed_income = [item for item in instruments if item.asset_class in {"GOVERNMENT_SECURITY", "TREASURY_BILL"}][:5]
        equities = [item for item in instruments if item.asset_class == "EQUITY"][:5]
        for item in fixed_income:
            price = latest_by_id[item.instrument_id].value
            quantity = max(item.lot_size, int(mandate.initial_investment_paise * 9 // 100 // price))
            quantity -= quantity % item.lot_size
            order_list.append(Order(item.instrument_id, "BUY", quantity))
        for item in equities:
            price = latest_by_id[item.instrument_id].value
            quantity = max(item.lot_size, int(mandate.initial_investment_paise // 100 // price))
            quantity -= quantity % item.lot_size
            order_list.append(Order(item.instrument_id, "BUY", quantity))
        proposal = Proposal(mandate.client_id, 0, as_of, tuple(order_list), "phase5-cli-demo",
                            "Small diversified synthetic demonstration orders; no real market performance implied.",
                            "phase5-cli-demo-1")
        rule_path = Path(__file__).resolve().parents[2] / "config" / "compliance_rules.yaml"
        with tempfile.TemporaryDirectory(prefix="atlas-demo-") as temp_dir:
            repository = StateRepository(Path(temp_dir) / "execution-demo.sqlite3")
            service = ExecutionService(repository, ComplianceEngine(load_compliance_rules(rule_path)),
                                       BrokerSimulator({item.instrument_id: item for item in instruments},
                                                       load_compliance_rules(rule_path).cost_model))
            service.open_account(mandate, timestamp=as_of - timedelta(days=1))
            result = service.execute(mandate, proposal, instruments, tuple(latest_by_id.values()), trading_session=20)
            print(f"Synthetic proposal report: {report.client_id}; source classification=synthetic; agent orders={len(report.proposed_orders.orders)}.")
            print(f"Execution demo: status={result.status}, fills={len(result.filled_quantities)}, costs={result.transaction_cost_paise} paise, slippage={result.slippage_paise} paise, version={result.resulting_snapshot_version}.")
            valid, issues = repository.verify_ledger(mandate.client_id)
            print(f"Ledger integrity: {'valid' if valid else 'invalid'}; replay matches={service.current_snapshot(mandate.client_id) == repository.reconstruct(mandate.client_id)}.")
            if result.status not in {"FILLED", "PARTIAL"} or not result.filled_quantities or not valid:
                raise RuntimeError(f"execution demo did not complete: {result.reasons or issues}")
    if args.risk_demo:
        as_of = datetime(2025, 1, 31, 16, 0, tzinfo=timezone.utc)
        sessions = tuple(datetime(2025, 1, day, 9, 0, tzinfo=timezone.utc) for day in range(2, 31))
        generated = SyntheticMarketDataProvider(instruments, seed=settings.seed).generate(sessions)
        provider = InMemoryMarketDataStore(generated.observations, {item.instrument_id:item for item in instruments})
        client = clients[0]
        initial = PortfolioSnapshot(client.client_id,0,client.initial_investment_paise,{},as_of-timedelta(days=1))
        proposal_report=AgentOrchestrator().propose(client,initial,instruments,provider,as_of=as_of)
        latest={}
        for row in generated.observations:
            if row.available_at and row.available_at<=as_of and (row.instrument_id not in latest or row.observed_at>latest[row.instrument_id].observed_at):
                latest[row.instrument_id]=row
        scenario_instrument=next(item for item in instruments if item.asset_class in {"GOVERNMENT_SECURITY","TREASURY_BILL"})
        scenario=PortfolioSnapshot(client.client_id,0,0,{scenario_instrument.instrument_id:1},as_of-timedelta(days=1))
        report=RiskAnalytics().analyze(client.client_id,scenario,{item.instrument_id:item for item in instruments},tuple(latest.values()),as_of=as_of)
        print(f"Risk report {report.client_id}: classification={report.data_classification}; synthetic={proposal_report.used_synthetic_data}; period={report.evaluation_timestamp.isoformat()}.")
        for name,metric in report.metrics.items(): print(f"  {name}: {metric.value if metric.value is not None else metric.status} ({metric.explanation})")
        risk_config=Path(__file__).resolve().parents[2]/"config"/"risk_rules.yaml"
        rules=load_risk_rules(risk_config)
        alerts=RiskMonitor(rules).evaluate(report,as_of=as_of)
        print(f"Risk alerts: {len(alerts)} under {rules.version}.")
        for alert in alerts: print(f"  {alert.severity} {alert.rule_id}: {alert.explanation}")
    if args.audit_demo or args.corrupt_ledger_demo:
        as_of=datetime(2025,1,31,16,0,tzinfo=timezone.utc)
        rules_path=Path(__file__).resolve().parents[2]/"config"/"compliance_rules.yaml"
        compliance_rules=load_compliance_rules(rules_path)
        with tempfile.TemporaryDirectory(prefix="atlas-audit-demo-") as temp_dir:
            repository=StateRepository(Path(temp_dir)/"audit.sqlite3")
            instrument_map={item.instrument_id:item for item in instruments}
            service=ExecutionService(repository,ComplianceEngine(compliance_rules),BrokerSimulator(instrument_map,compliance_rules.cost_model))
            selected=clients if args.all_clients else clients[:1]
            for client in selected:
                service.open_account(client,timestamp=as_of-timedelta(days=1))
            fixed_income=[item for item in instruments if item.asset_class in {"GOVERNMENT_SECURITY","TREASURY_BILL"}][:5]
            market=tuple(MarketObservation(item.instrument_id,as_of-timedelta(hours=2),as_of-timedelta(hours=1),100_000,"INR","paise_per_unit","atlas.synthetic.cli",ObservationKind.SYNTHETIC,{"seed":str(settings.seed),"demo":"phase6"},frozenset({QualityFlag.SYNTHETIC})) for item in fixed_income)
            for index,client in enumerate(selected):
                orders=[]
                for item in fixed_income:
                    quantity=max(1,client.initial_investment_paise*95//1000//100_000)
                    orders.append(Order(item.instrument_id,"BUY",quantity,order_id=f"phase6-audit-{index}-{item.instrument_id}"))
                proposal=Proposal(client.client_id,0,as_of,tuple(orders),"phase6-cli-demo","diversified synthetic fixed-income example; not actual performance",f"phase6-audit-proposal-{index}")
                result=service.execute(client,proposal,instruments,market,trading_session=20)
                if result.status not in {"FILLED","PARTIAL"}: raise RuntimeError(f"audit demo setup proposal rejected: {result.reasons}")
            if args.corrupt_ledger_demo:
                db=sqlite3.connect(repository.database_path)
                try:
                    db.execute("UPDATE ledger_events SET payload_json='{}' WHERE client_id=? AND event_type='FILL'",(selected[0].client_id,))
                    db.commit()
                finally: db.close()
                report=PortfolioAuditor(repository.database_path).audit_client(selected[0].client_id,instruments=instrument_map,audit_timestamp=as_of)
                print(f"Corrupted synthetic audit: client={report.client_id}; status={report.status}; findings={len(report.findings)}.")
                for finding in report.findings: print(f"  {finding.severity} {finding.finding_id}: {finding.explanation}")
                if report.status!="INVALID": raise RuntimeError("corrupted ledger was not reported INVALID")
            else:
                auditor=PortfolioAuditor(repository.database_path)
                reports=auditor.audit_all(instruments=instrument_map,audit_timestamp=as_of) if args.all_clients else (auditor.audit_client(selected[0].client_id,instruments=instrument_map,audit_timestamp=as_of),)
                for report in reports:
                    print(f"Synthetic audit: client={report.client_id}; status={report.status}; events={report.ledger_event_count}; hashes={'valid' if report.hash_chain_valid else 'invalid'}; cash_reconciled={report.cash_reconciled}; holdings_reconciled={report.holdings_reconciled}; version_reconciled={report.version_reconciled}.")
                    for finding in report.findings: print(f"  {finding.severity} {finding.finding_id}: {finding.explanation}")


def load_risk_rules(path):
    import yaml
    from atlas.risk import RiskRule,RiskRules
    try:
        with Path(path).open("r",encoding="utf-8") as stream: raw=yaml.safe_load(stream)
    except OSError as exc: raise FileNotFoundError(f"cannot read risk rules {path}: {exc}") from exc
    if not isinstance(raw,dict) or set(raw)!={"version","cooldown_seconds","rules"} or not isinstance(raw["rules"],list):
        raise ValueError("risk rules require version, cooldown_seconds and rules")
    rules=[]
    for row in raw["rules"]:
        if not isinstance(row,dict) or set(row)!={"rule_id","metric","threshold","direction","severity"}:
            raise ValueError("invalid risk rule fields")
        rules.append(RiskRule(row["rule_id"],row["metric"],float(row["threshold"]),row["direction"],row["severity"]))
    return RiskRules(str(raw["version"]),tuple(rules),int(raw["cooldown_seconds"]))


def _size_demo_orders(orders, mandate, snapshot, marks, instruments):
    """Trim only buys as needed to preserve mandate liquidity after configured costs."""
    orders=tuple(orders)
    if not orders:
        return orders
    rules_path=Path(__file__).resolve().parents[2]/"config"/"compliance_rules.yaml"
    costs=load_compliance_rules(rules_path).cost_model
    available=snapshot.cash_paise-mandate.minimum_liquidity_paise
    def paise_ceil(amount, rate):
        return int((Decimal(amount)*rate/Decimal(10_000)).to_integral_value(rounding=ROUND_CEILING))
    def projected(candidate):
        net=0
        for order in candidate:
            price=marks[order.instrument_id].value
            gross=order.quantity*price
            fee=max(paise_ceil(gross,costs.transaction_cost_bps),costs.minimum_cost_paise)
            slippage=paise_ceil(gross,costs.slippage_bps)
            net += gross+fee+slippage if order.side=="BUY" else -(gross-fee-slippage)
        return net
    if projected(orders)<=available:
        return orders
    buys=[order for order in orders if order.side=="BUY"]
    if not buys:
        return orders
    low,high=Decimal(0),Decimal(1)
    best=tuple(order for order in orders if order.side!="BUY")
    for _ in range(40):
        scale=(low+high)/2
        candidate=[]
        for order in orders:
            if order.side!="BUY":
                candidate.append(order)
                continue
            lot=instruments[order.instrument_id].lot_size
            quantity=int((Decimal(order.quantity)*scale).to_integral_value(rounding=ROUND_FLOOR))
            quantity=quantity//lot*lot
            if quantity:
                candidate.append(replace(order,quantity=quantity))
        if projected(candidate)<=available:
            low=scale
            best=tuple(candidate)
        else:
            high=scale
    return best


if __name__ == "__main__":
    main()
