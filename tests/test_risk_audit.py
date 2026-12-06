from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
from types import SimpleNamespace
from math import isfinite

import pytest

from atlas.audit import PortfolioAuditor
from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.execution.broker import BrokerSimulator
from atlas.execution.repository import StateRepository
from atlas.execution.service import ExecutionService
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import Order, PortfolioSnapshot, Proposal
from atlas.risk import RiskAnalytics, RiskMonitor, RiskRule, RiskRules

UTC=timezone.utc
T0=datetime(2025,1,1,16,tzinfo=UTC)


def observations(iid, values, *, source="verified-test-source", kind=ObservationKind.HISTORICAL):
    return tuple(MarketObservation(iid,T0+timedelta(days=i),T0+timedelta(days=i,hours=1),value,
        "INR","paise_per_unit",source,kind,{"fixture":"risk-audit"},
        frozenset({QualityFlag.VERIFIED}) if kind is ObservationKind.HISTORICAL else frozenset({QualityFlag.SYNTHETIC}))
        for i,value in enumerate(values))


def test_risk_analytics_small_sample_tail_drawdown_and_zero_volatility(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"
    rows=observations(iid,[100_000,110_000,99_000,108_900])
    snapshot=PortfolioSnapshot("risk-client",0,0,{iid:1},T0+timedelta(days=3))
    report=RiskAnalytics(rolling_window=2).analyze("risk-client",snapshot,instruments,rows,as_of=T0+timedelta(days=4))
    metric=report.metrics["total_return"]
    assert metric.value==pytest.approx(.089)
    assert report.metrics["maximum_drawdown"].value==pytest.approx(.10)
    returns=[.1,-.1,.1]
    losses=sorted(-x for x in returns)
    assert report.metrics["historical_var_95"].value==pytest.approx(.1)
    assert report.metrics["historical_cvar_95"].value==pytest.approx(.1)
    half_cash=replace(snapshot,cash_paise=108_900)
    diluted=RiskAnalytics().analyze("risk-client",half_cash,instruments,rows,as_of=T0+timedelta(days=4))
    assert diluted.metrics["total_return"].value==pytest.approx(1.05*.95*1.05-1)
    zero=RiskAnalytics().analyze("risk-client",snapshot,instruments,observations(iid,[10_000]*5),as_of=T0+timedelta(days=5))
    assert zero.metrics["annualized_volatility"].value==0
    assert zero.metrics["sharpe_ratio"].status=="unavailable"


def test_risk_unavailable_synthetic_future_missing_and_benchmark(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"
    snapshot=PortfolioSnapshot("risk-client",0,0,{iid:1},T0)
    synthetic=observations(iid,[100_000,110_000],kind=ObservationKind.SYNTHETIC)
    report=RiskAnalytics().analyze("risk-client",snapshot,instruments,synthetic,as_of=T0+timedelta(days=3))
    assert report.data_classification=="synthetic"
    assert report.metrics["total_return"].status=="unavailable"
    assert report.allocation is not None  # current scenario valuation may use synthetic marks
    assert "synthetic observations excluded from historical performance metrics" in report.metrics["total_return"].quality
    missing=RiskAnalytics().analyze("risk-client",snapshot,instruments,(),as_of=T0)
    assert missing.metrics["portfolio_beta"].status=="unavailable"
    with pytest.raises(ValueError):
        RiskAnalytics().analyze("risk-client",snapshot,instruments,observations(iid,[100_000]),as_of=T0-timedelta(seconds=1))


def test_benchmark_beta_tracking_error_frequency_and_provenance(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"; benchmark_id="NSE_SYNTH_EQUITY_01"
    returns=(100_000,110_000,99_000,108_900)
    held=observations(iid,returns)
    benchmark=observations(benchmark_id,returns,source="official-fixture")
    snapshot=PortfolioSnapshot("bench-client",0,0,{iid:1},T0+timedelta(days=3))
    report=RiskAnalytics(risk_free_rate=.02,rolling_window=2).analyze("bench-client",snapshot,instruments,held,
        benchmark_observations=benchmark,as_of=T0+timedelta(days=4))
    assert report.metrics["portfolio_beta"].value==pytest.approx(1)
    assert report.metrics["tracking_error"].value==pytest.approx(0)
    assert report.metrics["information_ratio"].status=="unavailable"
    assert report.metrics["sharpe_ratio"].observation_count==3
    from statistics import mean,stdev
    expected_sharpe=(mean([.1,-.1,.1])-.02/252)/stdev([.1,-.1,.1])*(252**.5)
    assert report.metrics["sharpe_ratio"].value==pytest.approx(expected_sharpe)
    assert any(row["source"]=="verified-test-source" and row["classification"]=="historical" for row in report.metrics["total_return"].provenance)
    irregular=tuple(replace(row,observed_at=row.observed_at+timedelta(days=10),available_at=row.available_at+timedelta(days=10)) if index==2 else row for index,row in enumerate(held))
    bad=RiskAnalytics().analyze("bench-client",snapshot,instruments,irregular,as_of=T0+timedelta(days=20))
    assert bad.metrics["annualized_volatility"].status=="unavailable"
    assert any("irregular or missing daily frequency" in note for note in bad.metrics["annualized_volatility"].quality)


def test_risk_exposures_concentration_drift_and_incomplete_valuation(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"; rows=observations(iid,[500_000,510_000])
    snapshot=PortfolioSnapshot("exposure-client",1,510_000,{iid:1},T0+timedelta(days=1))
    report=RiskAnalytics().analyze("exposure-client",snapshot,instruments,rows,as_of=T0+timedelta(days=2),target_allocation={"fixed_income":.5,"cash":.5})
    assert report.allocation["fixed_income"]==pytest.approx(.5)
    assert report.allocation["cash"]==pytest.approx(.5)
    assert report.instrument_exposures[iid]==pytest.approx(.5)
    assert report.asset_allocation_drift["cash"]==pytest.approx(0)
    assert report.liquidity_indicators["liquid"]==pytest.approx(.5)
    incomplete=PortfolioSnapshot("exposure-client",1,510_000,{iid:1,"UNKNOWN":1},T0)
    bad=RiskAnalytics().analyze("exposure-client",incomplete,instruments,rows,as_of=T0+timedelta(days=2))
    assert bad.allocation is None and bad.metrics["instrument_concentration"].status=="unavailable"


def test_cash_flow_aware_time_and_money_weighted_returns_and_simple_change(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    snapshot=PortfolioSnapshot("flow-client",0,0,{},T0+timedelta(days=30))
    t1=T0+timedelta(days=10); t2=T0+timedelta(days=20); t3=T0+timedelta(days=30)
    points=((T0,100),(t1,110),(t2,220),(t3,210))
    flows=((t2,100),)
    report=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=t3,
        cash_flows=flows,valuation_points=points)
    assert report.metrics["time_weighted_return"].value==pytest.approx(1.1*1.090909090909091*.9545454545454546-1)
    assert report.metrics["simple_value_change"].value==pytest.approx(1.10)
    assert report.metrics["money_weighted_return"].status=="available"
    withdrawal=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=t3,
        cash_flows=((t2,100),(t3,-40)),valuation_points=((T0,100),(t1,110),(t2,220),(t3,180)))
    assert withdrawal.metrics["time_weighted_return"].value==pytest.approx(.20)
    fee=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=t1,
        valuation_points=((T0,100),(t1,95)))
    assert fee.metrics["time_weighted_return"].value==pytest.approx(-.05)
    assert fee.metrics["simple_value_change"].value==pytest.approx(-.05)
    incomplete=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=t3,
        cash_flows=((t2,100),),valuation_points=((T0,100),(t3,220)))
    assert incomplete.metrics["time_weighted_return"].status=="unavailable"


def test_valuation_points_are_asof_aware_unique_sorted_and_not_mutated(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    snapshot=PortfolioSnapshot("flow-client",0,0,{},T0)
    later=T0+timedelta(days=2); earlier=T0
    points=[(later,120),(earlier,100)]
    original=points.copy()
    report=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=later,
        valuation_points=points)
    assert report.metrics["simple_value_change"].value==pytest.approx(.2)
    assert points==original
    offset_earlier=earlier.astimezone(timezone(timedelta(hours=5,minutes=30)))
    with pytest.raises(ValueError,match="unique"):
        RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=later,
            valuation_points=((earlier,100),(offset_earlier,110)))
    with pytest.raises(ValueError,match="after as_of"):
        RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=earlier,
            valuation_points=((earlier,100),(later,110)))
    with pytest.raises(ValueError,match="timezone-aware"):
        RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=later,
            valuation_points=((datetime(2025,1,1),100),(later,110)))
    with pytest.raises(ValueError,match="integer paise"):
        RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=later,
            valuation_points=((earlier,100),(later,1.5)))


@pytest.mark.parametrize("denominator",[None,0,-1])
def test_turnover_unavailable_without_positive_denominator(settings,denominator):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    snapshot=PortfolioSnapshot("turnover-client",0,0,{},T0)
    report=RiskAnalytics().analyze("turnover-client",snapshot,instruments,(),as_of=T0,
        turnover_paise=100,initial_investment_paise=denominator)
    assert report.portfolio_turnover.value is None
    assert report.portfolio_turnover.status=="unavailable"


@pytest.mark.parametrize("numerator",[-1,1.5,True])
def test_turnover_rejects_invalid_numerators(settings,numerator):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    snapshot=PortfolioSnapshot("turnover-client",0,0,{},T0)
    with pytest.raises(ValueError,match="turnover_paise"):
        RiskAnalytics().analyze("turnover-client",snapshot,instruments,(),as_of=T0,
            turnover_paise=numerator,initial_investment_paise=100)


def test_nonfinite_analytics_metric_is_unavailable():
    metric=RiskAnalytics._metric("bad",float("inf"),"available","computed",None,None,"test",0,"test",(),())
    assert metric.value is None and metric.status=="unavailable"


def test_unrepresentable_integer_market_price_is_excluded_without_overflow(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"
    row=MarketObservation(iid,T0,T0+timedelta(hours=1),10**1000,"INR","paise_per_unit",
        "synthetic-overflow-fixture",ObservationKind.SYNTHETIC,{"fixture":"overflow"},
        frozenset({QualityFlag.SYNTHETIC}))
    snapshot=PortfolioSnapshot("flow-client",0,0,{iid:1},T0)
    report=RiskAnalytics().analyze("flow-client",snapshot,instruments,(row,),as_of=T0+timedelta(hours=2))
    assert report.metrics["total_return"].status=="unavailable"
    assert report.allocation is None


def test_extreme_valuation_values_return_unavailable_metrics_safely(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    snapshot=PortfolioSnapshot("flow-client",0,0,{},T0)
    points=((T0,1),(T0+timedelta(days=1),10**1000))
    report=RiskAnalytics().analyze("flow-client",snapshot,instruments,(),as_of=points[-1][0],
        valuation_points=points)
    for name in ("time_weighted_return","money_weighted_return","simple_value_change"):
        assert report.metrics[name].value is None
        assert report.metrics[name].status=="unavailable"


def _xirr_value(settings, points, flows=(), *, as_of=None):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    terminal=points[-1][0]
    latest=max((terminal,*(when for when,_ in flows if isinstance(when,datetime))))
    as_of=as_of or latest
    snapshot=PortfolioSnapshot("xirr-client",0,0,{},points[0][0])
    report=RiskAnalytics().analyze("xirr-client",snapshot,instruments,(),as_of=as_of,
        valuation_points=points,cash_flows=flows)
    return report.metrics["money_weighted_return"]


YEAR=timedelta(days=365,hours=6)
HALF_YEAR=timedelta(days=182,hours=15)


@pytest.mark.parametrize(("terminal","expected"),[(110,0.10),(90,-0.10)])
def test_xirr_independent_annual_growth_and_loss_examples(settings,terminal,expected):
    metric=_xirr_value(settings,((T0,100),(T0+YEAR,terminal)))
    assert metric.status=="available"
    assert metric.value==pytest.approx(expected,abs=1e-12)


def test_xirr_opening_post_flow_deposit_is_not_counted_twice(settings):
    opening=T0; terminal=T0+YEAR
    metric=_xirr_value(settings,((opening,100),(terminal,110)),((opening,100),))
    assert metric.value==pytest.approx(.10,abs=1e-12)


def test_xirr_endpoint_flow_with_different_timezone_offset_is_same_instant(settings):
    opening=T0; terminal=T0+YEAR
    local_opening=opening.astimezone(timezone(timedelta(hours=5,minutes=30)))
    metric=_xirr_value(settings,((opening,100),(terminal,110)),((local_opening,100),))
    assert metric.value==pytest.approx(.10,abs=1e-12)


def test_xirr_interior_deposit_matches_independent_21_percent_example(settings):
    opening=T0; middle=T0+HALF_YEAR; terminal=T0+YEAR
    # At 21%, sqrt(1.21)=1.1 and 100 + 100/1.1 = 231/1.21.
    metric=_xirr_value(settings,((opening,100),(terminal,231)),((middle,100),))
    assert metric.value==pytest.approx(.21,abs=1e-12)


def test_xirr_interior_withdrawal_matches_independent_21_percent_example(settings):
    opening=T0; middle=T0+HALF_YEAR; terminal=T0+YEAR
    # At 21%, 100 = 50/1.1 + 66/1.21 from the investor perspective.
    metric=_xirr_value(settings,((opening,100),(terminal,66)),((middle,-50),))
    assert metric.value==pytest.approx(.21,abs=1e-12)


@pytest.mark.parametrize("flow_time",[T0-timedelta(days=1),T0,T0+YEAR])
def test_xirr_excludes_flows_outside_or_at_post_flow_valuation_endpoints(settings,flow_time):
    metric=_xirr_value(settings,((T0,100),(T0+YEAR,110)),((flow_time,50),),as_of=T0+YEAR+timedelta(days=2))
    assert metric.value==pytest.approx(.10,abs=1e-12)


def test_xirr_after_terminal_flow_does_not_change_historical_result(settings):
    terminal=T0+YEAR
    baseline=_xirr_value(settings,((T0,100),(terminal,110)))
    with_later_flow=_xirr_value(settings,((T0,100),(terminal,110)),
        ((terminal+timedelta(days=90),10_000_000),),as_of=terminal+timedelta(days=100))
    assert with_later_flow.value==pytest.approx(baseline.value,abs=1e-12)


def test_xirr_unsorted_and_duplicate_time_cash_flows_are_deterministic(settings):
    opening=T0; middle=T0+HALF_YEAR; terminal=T0+YEAR
    points=((opening,100),(terminal,231))
    ordered=_xirr_value(settings,points,((middle,50),(middle,50),(opening,999),(terminal,777)))
    shuffled=_xirr_value(settings,points,((terminal,777),(middle,50),(opening,999),(middle,50)))
    assert ordered.value==pytest.approx(.21,abs=1e-12)
    assert shuffled.value==ordered.value


@pytest.mark.parametrize("flow",[(datetime(2025,1,2),10),(None,10),("invalid",10),(T0+timedelta(days=1),1.5)])
def test_xirr_rejects_naive_invalid_and_non_integer_cash_flow_inputs(settings,flow):
    with pytest.raises((TypeError,ValueError)):
        _xirr_value(settings,((T0,100),(T0+YEAR,110)),(flow,))


@pytest.mark.parametrize("points",[
    ((T0,0),(T0+YEAR,110)),
    ((T0,100),(T0+YEAR,0)),
])
def test_xirr_nonpositive_opening_or_terminal_value_is_unavailable(settings,points):
    metric=_xirr_value(settings,points)
    assert metric.value is None and metric.status=="unavailable"
    assert "positive opening and terminal" in metric.explanation


def test_xirr_unbracketed_root_is_unavailable(settings):
    metric=_xirr_value(settings,((T0,100_000_000),(T0+YEAR,100)))
    assert metric.value is None and metric.status=="unavailable"
    assert "No XIRR root was bracketed" in metric.explanation


def test_xirr_missing_valuations_and_nonfinite_results_are_unavailable(settings):
    missing=_xirr_value(settings,((T0,100),))
    assert missing.value is None and missing.status=="unavailable"
    extreme=_xirr_value(settings,((T0,1),(T0+YEAR,10**1000)))
    assert extreme.value is None and extreme.status=="unavailable"
    if extreme.value is not None:
        assert isfinite(extreme.value)


def test_xirr_repeated_calculation_is_reproducible(settings):
    points=((T0,100),(T0+YEAR,231))
    flows=((T0+HALF_YEAR,100),)
    first=_xirr_value(settings,points,flows)
    second=_xirr_value(settings,points,flows)
    assert (first.value,first.status,first.explanation)==(second.value,second.status,second.explanation)


def test_risk_monitor_threshold_versioning_and_duplicate_cooldown(settings):
    instruments={x.instrument_id:x for x in instruments_from_settings(settings)}
    iid="GOI_SYNTH_GSEC_01"
    snapshot=PortfolioSnapshot("alert-client",0,0,{iid:1},T0+timedelta(days=3))
    report=RiskAnalytics().analyze("alert-client",snapshot,instruments,observations(iid,[100_000,120_000,90_000,100_000]),as_of=T0+timedelta(days=5))
    monitor=RiskMonitor(RiskRules("risk-v1",(RiskRule("DD","maximum_drawdown",.1,severity="CRITICAL"),),3600))
    alerts=monitor.evaluate(report,as_of=T0+timedelta(days=5))
    assert len(alerts)==1 and alerts[0].severity=="CRITICAL"
    assert monitor.evaluate(report,as_of=T0+timedelta(days=5,minutes=5))==()
    changed=RiskMonitor(RiskRules("risk-v2",(RiskRule("DD","maximum_drawdown",.01,severity="HIGH"),),0))
    assert len(changed.evaluate(report,as_of=T0+timedelta(days=5)))==1


@pytest.fixture
def audit_env(settings,tmp_path):
    instruments=tuple(instruments_from_settings(settings)); imap={x.instrument_id:x for x in instruments}
    mandate=next(x for x in generate_client_mandates(settings) if x.risk_profile=="Moderate")
    mandate=replace(mandate,initial_investment_paise=10_000_000,minimum_liquidity_paise=100_000,
                    maximum_asset_concentration=__import__("decimal").Decimal("0.95"),
                    minimum_fixed_income_exposure=__import__("decimal").Decimal("0"),
                    maximum_turnover=__import__("decimal").Decimal("1"),
                    permitted_instruments=frozenset(imap))
    repository=StateRepository(tmp_path/"audit.sqlite3")
    rules=load_compliance_rules(Path(__file__).resolve().parents[1]/"config"/"compliance_rules.yaml")
    service=ExecutionService(repository,ComplianceEngine(rules),BrokerSimulator(imap,rules.cost_model))
    service.open_account(mandate,timestamp=T0)
    iid="GOI_SYNTH_GSEC_01"
    market=observations(iid,[100_000])
    p=Proposal(mandate.client_id,0,T0+timedelta(days=1),(Order(iid,"BUY",10,order_id="audit-order-1"),),"test","audit test","audit-proposal-1")
    result=service.execute(mandate,p,instruments,market,trading_session=1)
    assert result.status=="FILLED"
    return mandate,instruments,repository,service,market


def test_independent_audit_valid_many_events_multiple_clients_and_read_only(audit_env):
    mandate,instruments,repository,service,market=audit_env
    for index in range(10):
        service.apply_cash_flow(mandate,100+index,timestamp=T0+timedelta(days=index+2))
    other=replace(mandate,client_id="AUDIT-OTHER")
    service.open_account(other,timestamp=T0)
    reports=PortfolioAuditor(repository.database_path).audit_all(instruments={x.instrument_id:x for x in instruments},audit_timestamp=T0+timedelta(days=20))
    assert len(reports)==2
    report=next(x for x in reports if x.client_id==mandate.client_id)
    assert report.status=="VALID" and report.hash_chain_valid
    assert report.reconstructed_positions==service.current_snapshot(mandate.client_id).positions
    assert len(report.fill_history)==1 and report.fill_history[0]["fees_paise"]>0
    assert len(report.turnover_events)==1 and report.reconstructed_turnover_paise>0
    with sqlite3.connect(repository.database_path) as db:
        before=db.execute("SELECT count(*),sum(length(payload_json)) FROM ledger_events").fetchone()
    PortfolioAuditor(repository.database_path).audit_client(mandate.client_id)
    with sqlite3.connect(repository.database_path) as db:
        after=db.execute("SELECT count(*),sum(length(payload_json)) FROM ledger_events").fetchone()
    assert before==after


@pytest.mark.parametrize("corruption",["payload","hash","deleted","reordered","snapshot_cash","snapshot_positions","snapshot_version","fee","turnover","reservation","negative_position","duplicate_fill","missing_fill"])
def test_adversarial_audit_detects_corruption_without_mutation(audit_env,corruption):
    mandate,instruments,repository,service,_=audit_env
    db=sqlite3.connect(repository.database_path)
    try:
        fill=db.execute("SELECT client_seq,order_id FROM ledger_events WHERE event_type='FILL'").fetchone()
        if corruption=="payload": db.execute("UPDATE ledger_events SET payload_json=? WHERE client_seq=?",('{"reference_notional_paise":1}',fill[0]))
        elif corruption=="hash": db.execute("UPDATE ledger_events SET current_event_hash='bad' WHERE client_seq=?",(fill[0],))
        elif corruption=="deleted": db.execute("DELETE FROM ledger_events WHERE client_seq=?",(fill[0],))
        elif corruption=="reordered":
            other_seq=fill[0]+1
            db.execute("UPDATE ledger_events SET client_seq=999 WHERE client_seq=?",(fill[0],))
            db.execute("UPDATE ledger_events SET client_seq=? WHERE client_seq=?",(fill[0],other_seq))
            db.execute("UPDATE ledger_events SET client_seq=? WHERE client_seq=999",(other_seq,))
        elif corruption=="snapshot_cash": db.execute("UPDATE accounts SET cash_paise=cash_paise+1 WHERE client_id=?",(mandate.client_id,))
        elif corruption=="snapshot_positions": db.execute("UPDATE accounts SET positions_json='{}' WHERE client_id=?",(mandate.client_id,))
        elif corruption=="snapshot_version": db.execute("UPDATE accounts SET version=version+1 WHERE client_id=?",(mandate.client_id,))
        elif corruption=="fee": db.execute("UPDATE ledger_events SET fees_paise=fees_paise+1 WHERE client_seq=?",(fill[0],))
        elif corruption=="turnover": db.execute("UPDATE turnover_events SET gross_notional_paise=gross_notional_paise+1")
        elif corruption=="reservation": db.execute("INSERT INTO turnover_reservations VALUES(?,?,?,?,?)",("orphan",mandate.client_id,1,100,T0.isoformat()))
        elif corruption=="negative_position": db.execute("UPDATE ledger_events SET side='SELL',quantity=999 WHERE client_seq=?",(fill[0],))
        elif corruption=="duplicate_fill":
            row=db.execute("SELECT * FROM ledger_events WHERE client_seq=?",(fill[0],)).fetchone()
            columns=[x[1] for x in db.execute("PRAGMA table_info(ledger_events)")]
            db.execute("DROP INDEX idx_unique_fill_order")
            values=list(row); values[1]=max(r[0] for r in db.execute("SELECT client_seq FROM ledger_events"))+1; values[2]="duplicate-event"; values[3]="FILL"; values[18]="0"*64; values[19]="bad"
            # Rehash is unnecessary: the inserted duplicate must still be detected.
            db.execute(f"INSERT INTO ledger_events({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",values)
        elif corruption=="missing_fill": db.execute("DELETE FROM ledger_events WHERE client_seq=?",(fill[0],))
        db.commit()
    finally: db.close()
    report=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id,instruments={x.instrument_id:x for x in instruments})
    assert report.status in {"INVALID","INCONCLUSIVE"}
    if corruption=="duplicate_fill": assert any(item.finding_id and "duplicate fill" in item.explanation for item in report.findings)
    if corruption=="fee": assert any("fill cost" in item.explanation for item in report.findings)
    with pytest.raises(sqlite3.OperationalError):
        readonly=sqlite3.connect(f"file:{repository.database_path}?mode=ro",uri=True)
        try: readonly.execute("UPDATE accounts SET cash_paise=0")
        finally: readonly.close()


def test_audit_missing_database_is_inconclusive(tmp_path):
    missing=tmp_path/"missing.sqlite3"
    report=PortfolioAuditor(str(missing)).audit_client("missing")
    assert report.status=="INCONCLUSIVE"
    assert not missing.exists()


@pytest.mark.parametrize("raw",["{broken", "[]", "null", '{"GOI_SYNTH_GSEC_01":"1"}', '{"GOI_SYNTH_GSEC_01":true}', '{"":1}', '{"GOI_SYNTH_GSEC_01":-1}'])
def test_auditor_reports_malformed_snapshot_positions_without_crashing(audit_env,raw):
    mandate,instruments,repository,_,_=audit_env
    with sqlite3.connect(repository.database_path) as db:
        db.execute("UPDATE accounts SET positions_json=? WHERE client_id=?",(raw,mandate.client_id))
    report=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id,
        instruments={x.instrument_id:x for x in instruments})
    assert report.status=="INVALID"
    assert any(item.explanation=="snapshot positions malformed" for item in report.findings)
    assert report.holdings_reconciled is None


def test_auditor_requires_complete_instrument_metadata(audit_env):
    mandate,instruments,repository,_,_=audit_env
    missing=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id,instruments={})
    assert missing.status=="INCONCLUSIVE"
    assert any(item.explanation=="fill instrument metadata" for item in missing.findings)
    incomplete={"GOI_SYNTH_GSEC_01":SimpleNamespace(instrument_id="GOI_SYNTH_GSEC_01",currency="INR",asset_class="",lot_size=1)}
    report=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id,instruments=incomplete)
    assert report.status=="INCONCLUSIVE"
    assert any(item.explanation=="fill instrument metadata" for item in report.findings)


def test_auditor_connection_is_sqlite_read_only(audit_env):
    mandate,_,repository,_,_=audit_env
    auditor=PortfolioAuditor(repository.database_path)
    connection=auditor._readonly_connection()
    try:
        assert connection.execute("PRAGMA query_only").fetchone()[0]==1
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("UPDATE accounts SET cash_paise=0 WHERE client_id=?",(mandate.client_id,))
    finally:
        connection.close()


def test_auditor_handles_non_integer_fill_quantity(audit_env):
    mandate,_,repository,_,_=audit_env
    with sqlite3.connect(repository.database_path) as db:
        db.execute("UPDATE ledger_events SET quantity='bad-quantity' WHERE client_id=? AND event_type='FILL'",(mandate.client_id,))
    report=PortfolioAuditor(repository.database_path).audit_client(mandate.client_id)
    assert report.status=="INVALID"
    assert any(item.explanation=="fill notional" for item in report.findings)


def test_audit_configured_position_limit(audit_env):
    mandate,instruments,repository,service,_=audit_env
    report=PortfolioAuditor(repository.database_path,maximum_position_quantity=5).audit_client(
        mandate.client_id,instruments={x.instrument_id:x for x in instruments})
    assert report.status=="INVALID"
    assert any(item.explanation=="position limit" for item in report.findings)
