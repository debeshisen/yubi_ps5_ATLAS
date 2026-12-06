"""Read-only dashboard views over persisted ATLAS records and processed data."""
from __future__ import annotations

import csv
import io
import json
from datetime import date
from typing import Any

import streamlit as st

from atlas.dashboard.charts import allocation_figure, bar_figure, nav_figure, series_figure
from atlas.dashboard.formatting import format_inr_paise, format_ratio


AGENTS = (
    ("Client profiling", "ClientProfilingAgent", "Mandate profile, objective, horizon and restrictions."),
    ("Market intelligence", "MarketIntelligenceAgent", "Point-in-time returns, volatility, correlation and regime analysis."),
    ("Portfolio allocation", "PortfolioAllocationAgent", "Target weights and the reasons for each recommendation."),
    ("Risk monitoring", "RiskMonitoringAgent", "Portfolio exposures, risk observations and availability states."),
    ("Rebalancing", "RebalancingAgent", "Threshold-based proposed orders and their explanations."),
    ("Orchestration", "AgentOrchestrator", "Version-bound unified proposal report."),
)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _field(value: Any, *keys: str, default=None):
    for key in keys:
        if isinstance(value, dict) and key in value:
            value = value[key]
        else:
            return default
    return value


def _filter(rows: list[dict], key: str, label: str, *, search=True, choices: dict[str, list[str]] | None = None,
            date_key: str | None = None) -> list[dict]:
    result = rows
    if search:
        query = st.text_input(f"Search {label}", key=f"{key}_search").strip().casefold()
        if query:
            result = [row for row in result if query in _json(row).casefold()]
    for field, options in (choices or {}).items():
        selected = st.multiselect(f"Filter by {field}", options, default=options, key=f"{key}_{field}_filter")
        if selected:
            result = [row for row in result if str(row.get(field, "")) in selected]
        else:
            result = []
    if date_key and result:
        valid_dates = []
        for row in result:
            try:
                valid_dates.append(date.fromisoformat(str(row.get(date_key, ""))[:10]))
            except ValueError:
                pass
        if valid_dates:
            bounds = st.date_input(f"{label} date range", value=(min(valid_dates), max(valid_dates)), key=f"{key}_dates")
            if isinstance(bounds, tuple) and len(bounds) == 2:
                lo, hi = bounds
                result = [row for row in result if lo <= _date(row.get(date_key)) <= hi]
    return result


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return date.min


def _table(rows: list[dict], *, key: str, page_size: int = 100, height: int = 430) -> int:
    if not rows:
        st.info("No records match the selected filters.")
        return 0
    normalized = [{k: _json(v) if isinstance(v, (dict, list, tuple)) else v for k, v in row.items()} for row in rows]
    query = st.text_input("Search this table", key=f"{key}_table_search").strip().casefold()
    if query:
        normalized = [row for row in normalized if query in _json(row).casefold()]
    filterable = []
    if normalized:
        for field in normalized[0]:
            options = sorted({str(row.get(field, "")) for row in normalized})
            if 1 < len(options) <= 30:
                filterable.append((field, options))
    if filterable:
        field = st.selectbox("Filter table by column", ["No column filter", *[item[0] for item in filterable]], key=f"{key}_filter_field")
        if field != "No column filter":
            options = next(values for name, values in filterable if name == field)
            chosen = st.multiselect(f"Keep {field} values", options, default=options, key=f"{key}_filter_values")
            normalized = [row for row in normalized if str(row.get(field, "")) in chosen]
    if not normalized:
        st.info("No records match the table search and filters.")
        return 0
    size = st.selectbox("Rows per page", (25, 50, 100, 250, 500), index=2 if page_size == 100 else 0, key=f"{key}_size")
    page_count = max(1, (len(normalized) + size - 1) // size)
    page = st.number_input("Page", min_value=1, max_value=page_count, value=1, step=1, key=f"{key}_page")
    start = (page - 1) * size
    visible = normalized[start:start + size]
    st.caption(f"Showing rows {start + 1:,}–{min(start + size, len(normalized)):,} of {len(normalized):,} filtered records. Click column headings to sort.")
    st.dataframe(visible, use_container_width=True, hide_index=True, height=height, key=f"{key}_dataframe")
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(normalized[0]), extrasaction="ignore")
    writer.writeheader()
    writer.writerows(normalized)
    st.download_button("Download all filtered rows (CSV)", buffer.getvalue().encode("utf-8-sig"),
                       file_name=f"atlas-{key}.csv", mime="text/csv", key=f"{key}_download")
    return len(visible)


def _metric(metrics: dict, name: str):
    record = metrics.get(name, {})
    return record.get("value") if record.get("status", "").casefold() == "available" else None


def _metrics(run, *, audit_required=True):
    """Compatibility helper: never expose metrics from an unaudited artifact."""
    if run is None or (audit_required and run.audit.status != "VALID"):
        return {}
    return _metric_rows(run.artifact)


def _run_label(run):
    return f"{run.run_id} · {run.audit.status} · {str(run.artifact.get('data_classification', 'unknown')).upper()}"


def _run_picker(data, key="persisted_run"):
    if not data.runs:
        return None
    idx = st.selectbox("Persisted run", range(len(data.runs)), format_func=lambda i: _run_label(data.runs[i]), key=key)
    return data.runs[idx]


def _metric_rows(artifact):
    analytics = artifact.get("analytics") or {}
    metrics = analytics.get("metrics") if isinstance(analytics, dict) else {}
    return metrics if isinstance(metrics, dict) else {}


def _account_rows(data):
    return list(data.accounts)


def _account_value(account):
    return account.get("nav_paise")


def _cash_allocation(data):
    total_nav = sum((row.get("nav_paise") or 0) for row in data.accounts if row.get("nav_paise") is not None)
    total_cash = sum(row.get("cash_paise", 0) for row in data.accounts)
    return total_cash / total_nav if total_nav else None


def overview(st, data):
    st.subheader("Executive overview")
    st.caption("Current account values are calculated from the persisted synthetic account ledger and its point-in-time synthetic marks.")
    accounts = _account_rows(data)
    valued = [row for row in accounts if row.get("nav_paise") is not None]
    total_nav = sum(row["nav_paise"] for row in valued) if valued else None
    total_cash = sum(row["cash_paise"] for row in accounts) if accounts else None
    c1, c2, c3 = st.columns(3)
    c1.metric("Aggregate portfolio value (50 demo accounts)", format_inr_paise(total_nav))
    c2.metric("Client accounts loaded", f"{len(accounts)} of 50")
    c3.metric("Combined cash balance", format_inr_paise(total_cash))
    c1, c2, c3 = st.columns(3)
    c1.metric("Aggregate holdings market value", format_inr_paise(sum(row.get("market_value_paise") or 0 for row in valued) if valued else None))
    c2.metric("Cash as share of aggregate NAV", format_ratio(_cash_allocation(data)))
    valid_runs = [run for run in data.runs if run.audit.status == "VALID"]
    c3.metric("Audited persisted runs", f"{len(valid_runs)} of {len(data.runs)}")
    st.caption("All portfolio values shown here are explicitly synthetic demo values; they are not actual Indian-market performance.")
    if accounts:
        chart_rows = [(row["client_id"], row["nav_paise"]) for row in valued]
        if chart_rows:
            st.plotly_chart(bar_figure([row[0] for row in chart_rows], [row[1] for row in chart_rows],
                title="Persisted account NAV by client · integer paise", y_title="INR paise"), use_container_width=True)
        rows = [{"Client ID": r["client_id"], "NAV (INR)": format_inr_paise(r.get("nav_paise")),
                 "Cash (INR)": format_inr_paise(r["cash_paise"]), "Holdings (INR)": format_inr_paise(r.get("market_value_paise")),
                 "Holdings": len(r["positions"]), "Version": r["version"], "As of": r.get("valuation_timestamp"),
                 "Data classification": r["classification"]} for r in accounts]
        _table(rows, key="executive_accounts")
    else:
        st.error(f"No persisted demo account rows were loaded. Database status: {data.database_status}")
    if data.runs:
        st.markdown("#### Persisted synthetic backtest runs")
        _table([{"Run ID": r.run_id, "Status": _field(r.artifact, "result", "status", default="unknown"),
                 "Audit": r.audit.status, "Classification": str(r.artifact.get("data_classification", "unknown")).upper(),
                 "Sessions": _field(r.artifact, "result", "sessions_evaluated"), "Artifact SHA-256": r.artifact_sha256}
                for r in data.runs], key="overview_runs", page_size=25)


def clients(st, data):
    st.subheader("Client portfolios")
    accounts = _account_rows(data)
    if not accounts:
        st.error(f"No persisted client accounts are readable ({data.database_status}).")
        return
    idx = st.selectbox("Select one of 50 clients", range(len(accounts)), format_func=lambda i: accounts[i]["client_id"], key="portfolio_client")
    account = accounts[idx]
    mandate = account.get("mandate") or {}
    positions = account["positions"]
    c1, c2, c3 = st.columns(3)
    c1.metric("Portfolio NAV", format_inr_paise(account.get("nav_paise")))
    c2.metric("Cash balance", format_inr_paise(account.get("cash_paise")))
    c3.metric("Portfolio snapshot version", str(account["version"]))
    st.write(f"**{mandate.get('client_name', mandate.get('client_id', account['client_id']))}** · {mandate.get('risk_profile', 'Risk profile unavailable')} · {mandate.get('objective', 'Objective unavailable')}")
    st.caption(f"Funded capital {format_inr_paise(account.get('initial_capital_paise'))} · last ledger update {account.get('last_update')} · marks as of {account.get('valuation_timestamp')} · SYNTHETIC demo data")
    detail = {k: v for k, v in mandate.items() if k not in {"client_id", "client_name", "risk_profile", "objective"}}
    with st.expander("Complete mandate restrictions and profile", expanded=True):
        st.json(detail)
    instruments = {row.get("instrument_id"): row for row in data.instruments}
    marks = data.demo_manifest.get("marks", {})
    position_rows = []
    labels, values = [], []
    for iid, quantity in sorted(positions.items()):
        mark = data.account_marks.get(iid) if hasattr(data, "account_marks") else None
        price = mark.get("value_paise") if mark else None
        market_value = quantity * int(price) if price is not None else None
        definition = instruments.get(iid, {})
        position_rows.append({"Instrument ID": iid, "Name": definition.get("display_name", definition.get("issuer", iid)),
            "Category": definition.get("asset_class", "Not configured"), "Quantity": quantity,
            "Price (INR)": format_inr_paise(price), "Market value (INR)": format_inr_paise(market_value),
            "Source": mark.get("source") if mark else "Unavailable", "Data classification": mark.get("classification") if mark else "Unavailable"})
        if market_value is not None:
            labels.append(iid); values.append(market_value)
    if account.get("cash_paise", 0):
        labels.append("Cash"); values.append(account["cash_paise"])
    if values:
        st.plotly_chart(allocation_figure(labels, values), use_container_width=True)
    _table(position_rows, key=f"client_{account['client_id']}_positions", page_size=25)
    with st.expander("Account ledger and provenance"):
        ledger = [row for row in data.ledger_events if row.get("client_id") == account["client_id"]]
        _table(ledger, key=f"client_{account['client_id']}_ledger", page_size=25)
        st.json({"data_classification": account["classification"], "valuation_timestamp": account["valuation_timestamp"],
                 "market_mark_sources": {iid: (data.account_marks.get(iid, {}).get("provenance", {})) for iid in positions}})


def agent_activity(st, data):
    st.subheader("Agent activity")
    records = list(data.agent_records)
    st.caption(f"Persisted agent decision reports: {len(records)} client runs · six agent stages per report.")
    if not records:
        st.error("No persisted agent decision records were found.")
        return
    for title, name, description in AGENTS:
        st.markdown(f"**{name}** — {description}")
    stage_counts = [len(records) for _ in AGENTS]
    st.plotly_chart(bar_figure([name for _, name, _ in AGENTS], stage_counts,
        title="Persisted client reports reaching each agent stage"), use_container_width=True)
    by_client = {row.get("client_id"): row for row in records}
    client_ids = sorted(by_client)
    selected = st.selectbox("Inspect persisted client decision", client_ids, key="agent_client")
    record = by_client[selected]
    report = record.get("proposal_report", {})
    st.write(f"Client **{selected}** · decision {record.get('decision_timestamp')} · snapshot version {_field(report, 'expected_snapshot_version', default='unavailable')} · classification **{record.get('classification', 'unknown')}**")
    st.markdown(f"**Profile:** {report.get('client_profile', 'Unavailable')}  \n**Risk profile:** {report.get('risk_profile', 'Unavailable')}  \n**Explanation:** {report.get('explanation', 'No persisted explanation')}")
    sections = (("Client profile", "client_profile"), ("Market analysis", "market_analysis"),
                ("Allocation and target weights", "target_allocation"), ("Risk observations", "risk_observations"),
                ("Rebalancing proposal", "proposed_orders"), ("Data quality and provenance", "data_quality_and_provenance"),
                ("Recommended instruments", "recommended_instruments"))
    for label, key in sections:
        with st.expander(label, expanded=key == "proposed_orders"):
            st.json(report.get(key, {"status": "UNAVAILABLE", "reason": "No persisted field was recorded"}))
    execution = record.get("execution", {})
    st.markdown("#### Persisted proposal and outcome")
    st.json({"proposal": record.get("proposal"), "execution": execution})
    st.caption(f"Source: {record.get('source')} · market observation provenance entries: {len(record.get('market_provenance', []))} · data classification: {record.get('classification')}")
    _table([{"Client ID": r.get("client_id"), "Decision timestamp": r.get("decision_timestamp"),
             "Snapshot version": _field(r, "proposal_report", "expected_snapshot_version"),
             "Proposed orders": len(_field(r, "proposal_report", "proposed_orders", "orders", default=[]) or []),
             "Execution status": _field(r, "execution", "status", default="NO_ORDERS"),
             "Data classification": r.get("classification")} for r in records], key="agent_records")


def _compliance_rows(data):
    rows = []
    for record in data.agent_records:
        execution = record.get("execution", {})
        for item in execution.get("compliance_decisions", []) or []:
            rows.append({"Client ID": record.get("client_id"), "Proposal ID": execution.get("proposal_id"),
                "Decision timestamp": item.get("decision_timestamp"), "Outcome": "APPROVED" if item.get("allowed") else "REJECTED",
                "Snapshot version": item.get("evaluated_snapshot_version"), "Ruleset": item.get("ruleset_version"),
                "Rejection reasons": "; ".join(item.get("rejection_reasons", [])),
                "Rules": "; ".join(f"{rule.get('rule_id')} — {'PASS' if rule.get('passed') else 'FAIL'}: {rule.get('reason', '')}" for rule in item.get("rule_results", [])),
                "Projected cash (INR)": format_inr_paise(_field(item, "projected_portfolio", "cash_paise")),
                "Projected turnover (INR)": format_inr_paise(_field(item, "projected_portfolio", "gross_turnover_paise"))})
    return rows


def compliance(st, data):
    st.subheader("Compliance centre")
    rows = _compliance_rows(data)
    if not rows:
        st.info("No compliance decisions were generated for persisted proposals.")
        return
    st.caption(f"Every persisted pre-trade compliance decision is listed below ({len(rows)}). Rejections retain each failed rule and reason.")
    outcomes = {name: sum(row["Outcome"] == name for row in rows) for name in ("APPROVED", "REJECTED")}
    st.plotly_chart(bar_figure(list(outcomes), list(outcomes.values()), title="Persisted compliance decisions by outcome"), use_container_width=True)
    choices = {"Outcome": sorted({row["Outcome"] for row in rows})}
    filtered = _filter(rows, "compliance", "compliance results", choices=choices)
    _table(filtered, key="compliance")
    selected = st.selectbox("Inspect compliance decision", range(len(filtered)),
                            format_func=lambda i: f"{filtered[i]['Client ID']} · {filtered[i]['Outcome']} · {filtered[i]['Decision timestamp']}", key="compliance_detail") if filtered else None
    if selected is not None:
        st.json(filtered[selected])
    st.caption("Configured rules are prototype controls, not legal or statutory advice.")


def _execution_rows(data):
    rows = []
    for record in data.agent_records:
        execution = record.get("execution", {})
        proposal = record.get("proposal") or {}
        order_by_id = {row.get("order_id"): row for row in proposal.get("orders", [])}
        for order_id, status in (execution.get("order_statuses", {}) or {}).items():
            order = order_by_id.get(order_id, {})
            filled = _field(execution, "filled_quantities", order_id, default=0)
            price = _field(execution, "average_execution_prices_paise", order_id)
            costs = _field(execution, "itemized_costs", order_id, default={})
            rows.append({"Client ID": record.get("client_id"), "Order ID": order_id, "Proposal ID": execution.get("proposal_id"),
                "Instrument ID": order.get("instrument_id"), "Side": order.get("side"), "Order quantity": order.get("quantity"),
                "Filled quantity": filled, "Unfilled quantity": _field(execution, "unfilled_quantities", order_id, default=0),
                "Status": status, "Execution session": order.get("execution_session"),
                "Average fill price (INR)": format_inr_paise(price), "Fees (INR)": format_inr_paise(_field(costs, "fees_paise")),
                "Slippage (INR)": format_inr_paise(_field(costs, "slippage_paise")),
                "Data source": record.get("source"), "Classification": record.get("classification")})
    for event in data.ledger_events:
        if event.get("event_type") in {"FILL", "TRADE"}:
            rows.append({"Client ID": event.get("client_id"), "Order ID": event.get("order_id"), "Proposal ID": event.get("proposal_id"),
                "Instrument ID": event.get("instrument_id"), "Side": event.get("side"), "Order quantity": event.get("quantity"),
                "Filled quantity": event.get("quantity"), "Unfilled quantity": 0, "Status": "LEDGER POSTED",
                "Execution session": event.get("trading_session"), "Average fill price (INR)": format_inr_paise(event.get("execution_price_paise")),
                "Fees (INR)": format_inr_paise(event.get("fees_paise")), "Slippage (INR)": format_inr_paise(event.get("slippage_paise")),
                "Cash movement (INR)": format_inr_paise(event.get("cash_movement_paise")), "Event ID": event.get("event_id"),
                "Source": event.get("current_event_hash"), "Classification": "SYNTHETIC demo account ledger"})
    return rows


def execution(st, data):
    st.subheader("Execution monitor")
    rows = _execution_rows(data)
    if not rows:
        st.info("The persisted proposals generated no order or transaction rows. See Agent Activity for the recorded no-order or rejection reasons.")
        return
    st.caption(f"Persisted order outcomes and ledger trades: {len(rows)} rows; these are demo simulator records, not brokerage instructions.")
    partial_count = sum(str(row.get("Status", "")).upper() in {"PARTIAL", "PARTIALLY_FILLED"} for row in rows)
    if partial_count:
        st.info(f"Persisted partial-fill outcomes: {partial_count}.")
    else:
        st.info("No partial fills were recorded in the persisted demo outcomes; this page shows the actual full fills and rejections present in the ledger.")
    status_counts = {}
    for row in rows:
        status_counts[row["Status"]] = status_counts.get(row["Status"], 0) + 1
    st.plotly_chart(bar_figure(list(status_counts), list(status_counts.values()), title="Persisted orders, fills and ledger outcomes"), use_container_width=True)
    filtered = _filter(rows, "execution", "orders and fills", choices={"Status": sorted({str(x["Status"]) for x in rows})})
    _table(filtered, key="execution")
    if data.ledger_events:
        st.markdown("#### Full account transaction ledger")
        _table([row for row in data.ledger_events], key="transaction_ledger")


def risk(st, data):
    st.subheader("Risk analytics")
    rows = list(data.risk_records)
    if not rows:
        st.error("No persisted risk analytics are available.")
        return
    client_ids = [row.get("client_id") for row in rows]
    selected = st.selectbox("Client risk report", client_ids, key="risk_client")
    record = next(row for row in rows if row.get("client_id") == selected)
    report = record.get("report", {})
    st.caption(f"Evaluation {report.get('evaluation_timestamp')} · classification {record.get('classification')} · all figures come from persisted risk analysis.")
    metrics = report.get("metrics", {})
    preferred = ("annualized_volatility", "sharpe_ratio", "sortino_ratio", "maximum_drawdown", "historical_var_95", "historical_cvar_95", "cagr", "time_weighted_return")
    for row_idx in range(0, len(preferred), 4):
        cols = st.columns(4)
        for col, name in zip(cols, preferred[row_idx:row_idx+4]):
            metric = metrics.get(name, {})
            val = metric.get("value") if metric.get("status") == "available" else None
            label = name.replace("_", " ").title()
            col.metric(label, format_ratio(val), help=metric.get("explanation", metric.get("reason", "Metric unavailable")))
    exposures = report.get("instrument_exposures", {})
    if exposures:
        labels, values = zip(*[(name, max(0, int(round(float(weight) * 100_000)))) for name, weight in exposures.items()])
        st.plotly_chart(allocation_figure(list(labels), list(values)), use_container_width=True)
        st.caption("Persisted instrument exposure weights, scaled to integer chart values for display.")
    elif report.get("allocation"):
        allocation = report["allocation"]
        names = list(allocation)
        weights = [max(0, int(round(float(allocation[name]) * 100_000))) for name in names]
        st.plotly_chart(allocation_figure(names, weights), use_container_width=True)
        st.caption("Allocation chart uses persisted allocation weights (display scaled to an integer chart value); no holdings exposure was recorded for this snapshot.")
    risk_rows = [{"Metric": name.replace("_", " ").title(), "Value": _format_risk_metric(m), "Status": m.get("status"),
                  "Method": m.get("methodology"), "Reason / quality": m.get("explanation", "; ".join(m.get("quality", []))),
                  "Observations": m.get("observation_count")} for name, m in metrics.items()]
    _table(risk_rows, key=f"risk_metrics_{selected}", page_size=25)
    with st.expander("Risk alerts, exposures and calculation provenance", expanded=True):
        st.json({"alerts": record.get("alerts", []), "instrument_exposures": exposures,
                 "sector_exposures": report.get("sector_exposures", {}), "liquidity_indicators": report.get("liquidity_indicators", {}),
                 "metric_provenance_summary": {name: m.get("provenance_summary", []) for name, m in metrics.items()},
                 "notes": report.get("notes", [])})
    st.info("Demo risk observations use synthetic prices. Historical performance analytics are shown as unavailable where source inputs do not support them.")


def _format_risk_metric(metric):
    value = metric.get("value")
    if value is None:
        return "Unavailable"
    if any(t in metric.get("name", "") for t in ("return", "drawdown", "volatility", "var", "cvar")):
        return format_ratio(value)
    return str(value)


def backtesting(st, data):
    st.subheader("Backtesting")
    run = _run_picker(data, "backtest_run")
    if run is None:
        st.info("No persisted run artifacts were found.")
        return
    artifact = run.artifact
    result = artifact.get("result", {})
    st.error(f"SYNTHETIC DEMONSTRATION — {run.run_id}. This is not actual Indian market performance.")
    st.write(f"Run status **{result.get('status', 'unknown')}** · independent artifact audit **{run.audit.status}** · sessions **{result.get('sessions_evaluated', 'unavailable')}** · hash `{run.artifact_sha256}`")
    if run.audit.status != "VALID":
        st.warning("Performance charts are withheld because the persisted artifact audit is not VALID.")
        return
    nav = [(str(e.get("session_date", "")), e.get("payload", {}).get("nav_paise")) for e in artifact.get("ledger_events", [])
           if e.get("event_type") == "VALUATION" and isinstance(e.get("payload", {}).get("nav_paise"), int)]
    st.plotly_chart(nav_figure(nav, "Synthetic demo NAV · integer paise"), use_container_width=True)
    metrics = _metric_rows(artifact)
    names = ("cagr", "time_weighted_return", "xirr", "annualized_volatility", "sharpe_ratio", "sortino_ratio", "maximum_drawdown")
    for idx in range(0, len(names), 4):
        cols = st.columns(4)
        for col, name in zip(cols, names[idx:idx+4]):
            metric = metrics.get(name, {})
            value = metric.get("value") if metric.get("status") == "AVAILABLE" else None
            col.metric(name.replace("_", " ").title(), format_ratio(value), help=metric.get("reason") or metric.get("methodology", "Persisted run analytics"))
    analytics = artifact.get("analytics") or {}
    wealth = [(r[0], r[1]) for r in analytics.get("cumulative_wealth", []) if isinstance(r, list) and len(r) == 2]
    if wealth:
        st.plotly_chart(series_figure(wealth, name="Synthetic portfolio", title="Synthetic cumulative wealth"), use_container_width=True)
    benchmarks = analytics.get("benchmark_returns", {})
    tri_key, pr_key = "NIFTY:50:TRI", "NIFTY:50:PR"
    st.markdown("#### Benchmark comparison")
    col1, col2 = st.columns(2)
    for col, key, label in ((col1, tri_key, "Nifty 50 TRI"), (col2, pr_key, "Nifty 50 PR")):
        points = [(row[0], row[1]) for row in benchmarks.get(key, []) if isinstance(row, list) and len(row) == 2]
        if points:
            col.plotly_chart(series_figure(points, name=label, title=f"{label} · separate benchmark series"), use_container_width=True)
        else:
            col.info(f"{label} comparison is unavailable for this synthetic demo run; no aligned benchmark series is persisted in the run artifact.")
    _table([{"Metric": name, "Value": metric.get("value"), "Status": metric.get("status"),
             "Method": metric.get("methodology"), "Reason": metric.get("reason"), "Observations": metric.get("observation_count")}
            for name, metric in metrics.items()], key=f"backtest_metrics_{run.run_id}")
    with st.expander("Run configuration, manifest, provenance and audit findings"):
        st.json({"configuration": artifact.get("run", {}).get("config"), "manifest": artifact.get("manifest"),
                 "audit": {"status": run.audit.status, "findings": [vars(x) for x in run.audit.findings]},
                 "artifact_sha256": run.artifact_sha256})


def audit(st, data):
    st.subheader("Audit centre")
    portfolio_reports = list(data.portfolio_audits)
    client_options = [row.client_id for row in portfolio_reports]
    valid_accounts = sum(getattr(row, "status", "") == "VALID" for row in portfolio_reports)
    valid_runs = sum(run.audit.status == "VALID" for run in data.runs)
    c1, c2, c3 = st.columns(3)
    inconclusive = sum(getattr(row, "status", "") == "INCONCLUSIVE" for row in portfolio_reports)
    c1.metric("Portfolio audits valid", f"{valid_accounts} of {len(portfolio_reports)}")
    c2.metric("Backtest artifact audits valid", f"{valid_runs} of {len(data.runs)}")
    c3.metric("Overall audit state", "VALID" if valid_accounts == len(portfolio_reports) and valid_runs == len(data.runs) and portfolio_reports else "ATTENTION")
    st.plotly_chart(bar_figure(["VALID", "INCONCLUSIVE", "INVALID", "VALID backtest runs"],
        [valid_accounts, inconclusive,
         sum(getattr(row, "status", "") == "INVALID" for row in portfolio_reports), valid_runs],
        title="Aggregate audit outcomes"), use_container_width=True)
    st.markdown("#### Individual portfolio audit reports")
    if portfolio_reports:
        idx = st.selectbox("Inspect client audit report", range(len(portfolio_reports)), format_func=lambda i: client_options[i], key="audit_client")
        report = portfolio_reports[idx]
        st.write(f"Client **{report.client_id}** · status **{report.status}** · ledger events {report.ledger_event_count} · account version {report.persisted_version}")
        _table([{"Finding ID": f.finding_id, "Severity": f.severity, "Explanation": f.explanation,
                 "Event ID": f.event_id, "Order ID": f.order_id, "Expected state": f.expected_state,
                 "Actual state": f.actual_state, "Recommended investigation": f.recommended_investigation}
                for f in report.findings], key=f"audit_findings_{report.client_id}", page_size=25)
        st.json({"audit_id": report.audit_id, "audit_timestamp": report.audit_timestamp.isoformat(),
                 "first_event_id": report.first_event_id, "last_event_id": report.last_event_id,
                 "hash_chain_valid": report.hash_chain_valid, "cash_reconciled": report.cash_reconciled,
                 "holdings_reconciled": report.holdings_reconciled, "version_reconciled": report.version_reconciled,
                 "reconstructed_cash_paise": report.reconstructed_cash_paise,
                 "persisted_cash_paise": report.persisted_cash_paise,
                 "reconstructed_positions": dict(report.reconstructed_positions),
                 "persisted_positions": dict(report.persisted_positions)})
    else:
        st.info("No persisted portfolio audit reports are available.")
    st.markdown("#### Individual backtest run audits")
    _table([{"Run ID": run.run_id, "Audit status": run.audit.status, "Artifact hash": run.artifact_sha256,
             "Ledger events": run.audit.ledger_event_count, "Findings": len(run.audit.findings),
             "Classification": str(run.artifact.get("data_classification", "unknown")).upper()} for run in data.runs], key="audit_runs", page_size=25)
    selected_run = _run_picker(data, "audit_run")
    if selected_run:
        st.json({"run_id": selected_run.run_id, "status": selected_run.audit.status,
                 "findings": [vars(x) for x in selected_run.audit.findings], "artifact_sha256": selected_run.artifact_sha256})
    st.caption("Audit records are read-only; the dashboard does not repair or alter ledger events or artifacts.")


def readiness(st, data):
    st.subheader("Market data and readiness")
    st.markdown("### Historical evaluation readiness: **BLOCKED**")
    st.error("Actual historical evaluation remains blocked by unresolved source-use rights, incomplete corporate-action history, missing ITC Hotels prices, inferred NSE end-of-day availability and illustrative execution assumptions.")
    st.caption("The 11 selected equities are not a market-wide sample. Nifty 50 PR and TRI are kept as distinct datasets. Raw downloaded files and processed datasets remain unchanged.")
    market = list(data.market_rows)
    equities = [r for r in market if r.get("instrument_id", "").startswith("NSEEQ:")]
    benchmarks = [r for r in market if r.get("instrument_id", "").startswith("NIFTY:")]
    files = sorted({r.get("source_file") for r in benchmarks if r.get("source_file")})
    c1, c2, c3 = st.columns(3)
    c1.metric("NSE securities with data", f"{len({r.get('symbol') for r in equities})} of 11")
    c2.metric("NSE equity observations", f"{len(equities):,}")
    c3.metric("Nifty PR/TRI source files", f"{len(files)} of 6")
    c1, c2 = st.columns(2)
    c1.metric("Nifty benchmark observations", f"{len(benchmarks):,}")
    c2.metric("Verified source manifests", f"{sum(r.get('status') == 'PASS' for r in data.datasets)} of {len(data.datasets)}")
    st.markdown("#### Processed historical series")
    if not market:
        st.error("No processed historical market observations were loaded from the configured data directory.")
        return
    type_options = ["NSE equity", "Nifty 50 PR", "Nifty 50 TRI"]
    kind = st.radio("Series type", type_options, horizontal=True, key="market_kind")
    if kind == "NSE equity":
        options = sorted({r["instrument_id"] for r in equities})
        selected_iid = st.selectbox("NSE security", options, format_func=lambda iid: next((r["symbol"] for r in equities if r["instrument_id"] == iid), iid), key="market_equity") if options else None
        selected_file = None
        base = [r for r in equities if r.get("instrument_id") == selected_iid]
    else:
        series = "TRI" if kind.endswith("TRI") else "PR"
        series_key = "total_return" if series == "TRI" else "price_return"
        options = sorted({r["source_file"] for r in benchmarks if r.get("series_type", "").casefold() == series_key})
        selected_file = st.selectbox(f"{kind} source file", options, key=f"market_file_{series}") if options else None
        base = [r for r in benchmarks if r.get("series_type", "").casefold() == series_key and (selected_file is None or r.get("source_file") == selected_file)]
        selected_iid = f"NIFTY:50:{series}"
    if not base:
        st.warning("No records match the selected processed source file.")
        return
    dates = sorted({r.get("session_date") for r in base if r.get("session_date")})
    bounds = st.date_input("Chart and table date range", value=(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])), key="market_dates") if dates else ()
    filtered = base
    if isinstance(bounds, tuple) and len(bounds) == 2:
        filtered = [r for r in base if bounds[0] <= _date(r.get("session_date")) <= bounds[1]]
    if filtered:
        points = [(r["session_date"], r["chart_value"] / 100 if r.get("unit") == "paise_per_unit" else r["chart_value"]) for r in filtered]
        title = f"{kind} · {selected_iid}" + (f" · {selected_file}" if selected_file else "")
        st.plotly_chart(series_figure(points, name=selected_iid, title=title), use_container_width=True)
    st.caption(f"Chart points: {len(filtered):,} · source file: {selected_file or (filtered[0].get('source_file') if filtered else 'unavailable')} · classification: {filtered[0].get('classification', 'unknown') if filtered else 'unknown'}")
    table_rows = [{"Instrument ID": r.get("instrument_id"), "Name / symbol": r.get("symbol"), "Session date": r.get("session_date"),
        "Observed timestamp": r.get("observed_at"), "Available timestamp": r.get("available_at"),
        "Value": format_inr_paise(int(r["value"])) if r.get("unit") == "paise_per_unit" and str(r.get("value", "")).lstrip("-").isdigit() else r.get("value"),
        "Currency": r.get("currency"), "Units": r.get("unit"), "Series": r.get("series_type"),
        "Data classification": r.get("classification"), "Source": r.get("source"), "Source file": r.get("source_file"),
        "Source SHA-256": r.get("source_sha256"), "Quality flags": r.get("quality_flags")} for r in filtered]
    _table(table_rows, key=f"market_{kind.replace(' ', '_')}")
    detail_index = st.selectbox("Inspect observation provenance", range(len(filtered)),
        format_func=lambda i: f"{filtered[i]['session_date']} · {filtered[i].get('value')} · {filtered[i].get('source_file')}", key="market_detail") if filtered else None
    if detail_index is not None:
        row = filtered[detail_index]
        st.json({"source": row.get("source"), "source_file": row.get("source_file"), "sha256": row.get("source_sha256"),
                 "classification": row.get("classification"), "provenance": row.get("provenance"), "quality_flags": row.get("quality_flags")})
    st.markdown("#### Eleven selected NSE securities in the processed dataset")
    equity_groups = {}
    for row in equities:
        group = equity_groups.setdefault(row["instrument_id"], {"Instrument ID": row["instrument_id"],
            "Symbol": row["symbol"], "Observations": 0, "First session": row["session_date"],
            "Last session": row["session_date"], "Source file": row["source_file"], "SHA-256": row.get("source_sha256"),
            "Classification": row.get("classification")})
        group["Observations"] += 1
        group["First session"] = min(group["First session"], row["session_date"])
        group["Last session"] = max(group["Last session"], row["session_date"])
    _table(list(equity_groups.values()), key="nse_security_inventory", page_size=25)
    st.markdown("#### Source-manifest and readiness checks")
    _table(list(data.datasets), key="market_manifests")
    st.dataframe([{"Control": "Corporate-action coverage", "Status": "INCOMPLETE"},
                  {"Control": "NSE EOD availability", "Status": "INFERRED, VERSIONED ASSUMPTION"},
                  {"Control": "NSE/Nifty data-use rights", "Status": "UNVERIFIED"},
                  {"Control": "Universe scope", "Status": "11 selected securities; not market-wide"},
                  {"Control": "ITC Hotels child-instrument prices", "Status": "MISSING; ITC demerger crossing blocked"}], use_container_width=True, hide_index=True)
