# ATLAS Phase 9 Dashboard Verification

Date: 2026-12-05 (Asia/Calcutta)

## Live acceptance checks

- Streamlit launched at `http://localhost:8501`.
- `http://127.0.0.1:8501/_stcore/health` returned **HTTP 200** with body `ok`.
- Browser inspection showed the populated dashboard after a page reload; the deterministic demo data remained present.
- The client selector exposed **50 options**. Individual details changed between ATLAS-0001 and ATLAS-0003; the latter showed holdings and a non-zero account version.
- The Market Data page showed separate `Nifty 50 PR` and `Nifty 50 TRI` series selectors, source-file selectors, charts and observation tables. The selected PR and TRI charts each loaded 249 actual processed observations from their own 2023–2024 file. NSE stock selection rendered an actual 745-row series.
- Page navigation, chart rendering, current table records and audit/error states were inspected in the browser. After correcting the Audit Centre dataclass access, the live app was restarted; all portfolio and run audit summaries then rendered without page errors.
- The tables implement search, category filtering where useful, column sorting, pagination and CSV download controls. Per the user's instruction to stop browser inspection once the dashboard was confirmed working, CSV download was not separately triggered.

## Page-by-page rendered data

| Page | Persisted records shown | Plotly charts | Visible tables | Browser status |
|---|---:|---:|---:|---|
| Executive Overview | 50 accounts; 2 synthetic runs | 1 | 2 (50 account rows; 2 run rows) | PASS |
| Client Portfolios | 50 selectable accounts; individual quantities/marks/mandates and ledger details | 1 | 2 (position and ledger tables) | PASS |
| Agent Activity | 50 client reports; all 6 named agent stages and explanations | 1 | 1 (50 client reports) | PASS |
| Compliance Centre | 66 decisions: 32 approvals, 34 rejections, rule outcomes and reasons | 1 | 1 (66 decision rows) | PASS |
| Execution Monitor | 436 rejected order results, 186 fills, 186 matching ledger-posted trade rows; 302 ledger events | 1 | 2 (808 outcome rows; 302 transaction events) | PASS |
| Risk Analytics | 50 persisted reports, metric availability, exposures and alerts | 1 | 1 (25 metric rows per selected client) | PASS |
| Backtesting | 2 audited synthetic runs, 55 sessions per run, NAV and performance analytics | 2 | 1 (per-run metrics) | PASS |
| Audit Centre | 50 portfolio audit reports (50 VALID); 2 backtest artifact audits (2 VALID) | 1 | 1 (2 run audits; selected client report shown in detail) | PASS |
| Market Data & Readiness | 11 securities; 8,195 equity observations; 6 Nifty PR/TRI files; 1,490 benchmark observations | 1 | 4 (filtered observations, security inventory, manifests and readiness controls) | PASS |

The page table/chart counts describe the rendered default view observed in the browser. Row-level tables paginate rather than dropping the remaining records. No partial-fill result was present in the persisted demonstration; the page shows this empty state rather than inventing a partial fill. On Market Data, each of the six benchmark files is independently selectable; all 745 stock observations and the observations in each benchmark file remain available through date filters and pagination.

## Persistent data and truth labels

- Dashboard demo records are stored under `data/dashboard_demo/`, separate from the Phase 5 authoritative client repository.
- Current synthetic account values use persisted synthetic marks with explicit observation/availability timestamps and provenance. The overview labels aggregate values as synthetic.
- Backtest run pages prominently state **SYNTHETIC DEMONSTRATION — not actual Indian market performance**. These generated demonstration runs are not based on the supplied NSE equity or Nifty history.
- Processed historical Market Data observations remain labelled HISTORICAL and show source file, SHA-256, timestamps, units, and provenance. Nifty PR and TRI are never substituted.
- One source manifest is blocked (the AMFI raw/processed file is absent from this project's current data root); 17 of 18 manifest checks passed. Historical evaluation remains blocked by rights and corporate-action/ITC Hotels/availability assumptions.
- No raw or processed CSV/JSONL historical market file was modified.

## Final automated checks

- `py -3.11 -m pytest -q` — **262 passed, 0 failed**.
- `python -m compileall -q src` — **passed**.
