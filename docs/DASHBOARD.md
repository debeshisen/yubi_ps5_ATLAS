# ATLAS Dashboard

## Install and launch

From the repository root:

```powershell
python -m pip install -r requirements.lock
$env:PYTHONPATH='src'; streamlit run src/atlas/dashboard/app.py --server.address 127.0.0.1 --server.port 8501
```

The application is read-only. It does not create demo records, execute orders, run a backtest, import data or repair state at startup.

## Populate the local demonstration

To create the deterministic 50-client synthetic demonstration once, run:

```powershell
$env:PYTHONPATH='src'; py -3.11 -m atlas.dashboard.seed_demo
```

This stages its database, agent/risk/audit records, synthetic marks and two synthetic backtest runs under `data/dashboard_demo/`, then publishes the complete set. Seed 4205 is used for the client demonstration and seeds 4205/7319 for the two runs. The generated data are separate from the Phase 5 authoritative client repository and from raw/processed historical datasets. The script refuses to overwrite an existing demo directory. Remove or move that directory deliberately before creating a fresh demonstration.

The default dashboard database is `data/dashboard_demo/accounts.sqlite3`. `ATLAS_DB_PATH` can point to another database; the dashboard uses SQLite query-only mode. Persisted Phase 7B run artifacts can also be read from `data/backtest/runs/`.

## Pages

The application has nine pages: Executive Overview, Client Portfolios, Agent Activity, Compliance Centre, Execution Monitor, Risk Analytics, Backtesting, Audit Centre, and Market Data & Readiness. Each reads persisted records; tables include search, applicable category filters, sorting, pagination and CSV export. Page selectors open complete client, instrument, observation, run or audit details. Plotly charts use the same loaded rows or calculations presented in the page tables.

- **Executive Overview:** sums integer-paise account cash and holdings marked with persisted point-in-time prices across 50 demo accounts; shows per-client NAV and run status.
- **Client Portfolios:** all 50 clients are selectable; holdings, quantities, marks, account versions, mandates, ledger events and mark provenance are shown.
- **Agent Activity:** persisted unified decision reports contain the six agent stages, recommendations, explanations and market provenance.
- **Compliance Centre:** every stored approval/rejection is listed with rule outcomes and violation reasons.
- **Execution Monitor:** order results, fills, partial-fill status when present, itemized costs and the full account transaction ledger are visible. No order-routing interface exists.
- **Risk Analytics:** displays persisted risk metrics, availability reasons, exposures, alerts and provenance. Unsupported historical metrics remain unavailable.
- **Backtesting:** shows persisted run NAV/performance analytics only after an independent VALID artifact audit. Dashboard demo runs are prominently labelled **SYNTHETIC** and are not actual Indian-market performance.
- **Audit Centre:** individual portfolio and run reports, findings and aggregate statuses are shown. The auditor is read-only and does not repair data.
- **Market Data & Readiness:** actual processed observations for the 11 selected NSE symbols and six separate Nifty PR/TRI files are accessible with date filters, source-file selectors, pagination, hashes and provenance.

## Verification and known limits

The live Phase 9 acceptance record is in `DASHBOARD_VERIFICATION.md`. At verification, the current demo showed 50 accounts, 50 agent/risk/audit records, two audited synthetic runs, 8,195 processed equity observations, and 1,490 Nifty observations across six files.

One source manifest is blocked because its AMFI raw/processed file is not available under the current project data root. NSE and Nifty records retain their existing historical source labels and provenance. Historical backtesting remains **BLOCKED** by unresolved source-use rights, incomplete corporate-action coverage, missing ITC Hotels prices, inferred NSE availability and illustrative cost/liquidity assumptions. The 11-symbol sample is not market-wide. Nifty PR and TRI are not substituted.

No market data are fetched by the dashboard. No raw or processed market files are changed. Audit validity establishes internal consistency only, not external source truth or licensing permission.
