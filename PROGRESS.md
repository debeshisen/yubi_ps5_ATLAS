# ATLAS Progress

## Yubi submission preparation (documentation and repository organization)

- Preserved source at `src/atlas/`; organized existing design, risk, audit, execution, dashboard and stress documents under `docs/` without duplicate copies. Added README, eight-section submission, benchmark report, final checklist and repository structure guide.
- Added exact Python dependency pins and `requirements.lock`; generated from installed Python 3.11 dependencies. Clean-checkout dependency installation cannot be verified while package-index access is blocked.
- Current project remains in the existing `atlas/` folder. Renaming it to `ATLAS-YUBI-PS5/` was blocked by a process-held directory, so no duplicate tree was created. The official Yubi guideline PDF was not present in the available workspace/attachments; the submission follows the required headings and limit supplied in the task.
- Verified existing seeded sample command runtime: `py -3.11 -m atlas.cli --agents-demo` completed in approximately 0.70 seconds. This is a small synthetic demo, not a full challenge run. Challenge runtime and challenge-level 50-client/504-session outcomes remain unverified.
- Final organized-root checks: **262 tests passed in 21.48 seconds**, compilation passed, the documented synthetic CLI demo passed with 13 simulated fills and a VALID audit, and Streamlit health at port 8502 returned HTTP 200. Markdown links resolved; `SUBMISSION.md` is 653 words with all eight required sections.
- `atlas/` has no Git metadata, so the lockfile is present locally but is not committed. A clean dependency install could not be completed under the unavailable package index; see the checklist. Historical readiness, full challenge runtime and Phase 10 remain unverified/not started.

## Current status

**Phase 9 read-only Streamlit and Plotly dashboard implemented and populated.** All nine pages render persisted demo accounts, agent/compliance/execution/risk/audit records, synthetic backtest runs and processed NSE/Nifty observations. The local site was started at `http://localhost:8501`, returned HTTP 200 from Streamlit health, and was inspected in the browser. Actual historical readiness remains blocked; synthetic run outputs are explicitly labelled. Raw and processed market files were not changed.

## Phase 9 — Streamlit and Plotly dashboard

- Added `src/atlas/dashboard/` with a read-only data-access layer, application shell, nine page views, INR/percentage formatting and Plotly charts. Generated a deterministic, separately persisted 50-client dashboard demonstration under `data/dashboard_demo/`; it uses the existing execution service, six-agent orchestrator, risk analytics, independent portfolio auditor and historical simulation runner without touching the Phase 5 authoritative client store.
- Pages: Executive Overview, Client Portfolios, Agent Activity, Compliance Centre, Execution Monitor, Risk Analytics, Backtesting, Audit Centre and Market Data & Readiness.
- Account SQLite access uses URI `mode=ro` and `PRAGMA query_only=ON`. Persisted run artifacts are verified and passed through `BacktestAuditor`; curves and metric values are shown only for `VALID` artifacts. No simulation, compliance, trade, importer or repair actions are exposed.
- Synthetic data retain a visible `SYNTHETIC` label. Current historical-readiness blockers are displayed on overview and readiness pages; Nifty TRI and PR are rendered as separate series. Missing marks/metrics are shown unavailable. Every table has search, compact categorical filters where practical, sorting, pagination and CSV export.
- Market Data visibly loads all 11 selected NSE securities (8,195 processed observations) and all six separate Nifty PR/TRI files (1,490 observations). Source file, hashes, availability, classification and row provenance are inspectable.
- Added responsive metric styling and corrected Indian rupee digit grouping. Audit Centre now renders the actual `AuditReport` contract. Portfolio audit replay validates 50 of 50 demo accounts; both persisted synthetic runs audit VALID.
- Added Streamlit/Plotly dependencies, `docs/DASHBOARD.md` and `docs/DASHBOARD_VERIFICATION.md` with page counts, live results and limitations.
- Complete suite: **262 passed, 0 failed**; `python -m compileall -q src` passed. Streamlit health endpoint returned HTTP 200 (`ok`). Browser verification recorded all nine pages, multiple clients, separate PR/TRI selection, chart/table counts and persistent data after page refresh. Phase 10 has not started.

## Phase 8 — adversarial testing, market stress and safety verification

- Added `src/atlas/stress/` with immutable versioned scenarios and deterministic integer-paise OHLC transformations. It preserves synthetic provenance and refuses historical-bar transformations.
- Added `config/stress_scenarios/market_stress.yaml`: synthetic crash/recovery, overnight gap/volatility, prolonged decline, zero volume, missing/stale prices and halt cases. API supports sector-targeted declines and inconsistent-data fault records.
- Added explicit `BarFault` records; missing and halted bars are omitted, stale bars carry `QualityFlag.STALE`, and inconsistent data is never emitted as a valid bar. No forward fill is performed.
- Added stress tests against `InMemoryMarketBarProvider` and the actual `HistoricalBacktestRunner`, plus temporary-SQLite `ExecutionService` rollback, duplicate request and stale-version tests. Independent artifact tests verify malformed files, summary tampering and read-only audit behavior.
- Tightened `BacktestAuditor` to compare `sessions_evaluated` with the persisted manifest summary and configured run calendar after an adversarial test found the prior gap.
- Added `docs/STRESS_TEST_REPORT.md` and `docs/SAFETY_VERIFICATION.md`; raw/processed historical files and Phase 5 client reference repositories were not modified.
- Phase 8 added **8 tests**; the stress/safety/audit focused group passed **25 tests**. Full suite: **254 passed, 0 failed**. `python -m compileall -q src tests` passed. Base CLI, agent demo, execution demo, risk demo, single/all-client audit and deliberate corruption CLI demonstrations passed. See `TEST_REPORT.md`.

Phase 7B.6 readiness remains **BLOCKED** for actual historical-performance runs by source-use rights, absent run-level hash pins, incomplete action coverage and missing ITC Hotels prices. Dashboard work does not change these gates.

## Phase 7B.6 — artifact persistence, independent audit and readiness

- Added `src/atlas/backtest/artifacts.py`: atomic, immutable run-specific `run.json` plus detached SHA-256; duplicate run IDs cannot overwrite artifacts. Operational filesystem timestamps remain outside deterministic result bytes.
- Added `src/atlas/backtest/audit.py`: read-only independent auditor verifies artifact, manifest, configuration, dataset and action hashes; raw event chain and chronology; cash, holdings, receivables, action entitlements, fees, slippage, NAV, point-in-time inputs, version-bound orders, strict later-session fills, compliance, benchmark alignment and reported analytics.
- Added `src/atlas/backtest/readiness.py`: actual local raw/processed NSE/Nifty files are checked against manifests and SHA-256, PIT equity/TRI overlap, source provenance, action coverage, ITC Hotels, rights evidence, assumptions and 11-stock scope. Historical/mixed runner inputs require this evaluator and block when the outcome is BLOCKED.
- Actual supplied-data readiness: **BLOCKED**. The files/manifests verify; **744** common point-in-time eligible equity/TRI sessions cover 05-Dec-2023 through 03-Dec-2026 (final stock close withheld), exceeding 504. Nifty TRI and PR each have 745 supplied observations. Data rights and run hash pins are unverified/missing; action completeness is false; ITC Hotels marks are absent; costs/liquidity assumptions remain restricted.
- Added 17 persistence, independent replay, tamper, timing, metric, benchmark, interruption, no-overwrite, dataset-rehash, Phase 5 isolation and actual-data readiness tests. Synthetic fixtures remain explicitly non-performance results.
- Full suite: **246 passed, 0 failed**. `python -m compileall -q src tests` passed. `$env:PYTHONPATH='src'; python -m atlas.cli` passed and loaded 60 synthetic mandates and 13 instrument definitions.

## Phase 7B.5 — chronological multi-session runner

- Added `src/atlas/backtest/runner.py`, exported `HistoricalBacktestRunner` and `HistoricalRunArtifact`, and added `INCOMPLETE` to the typed run statuses.
- The runner receives explicit instrument calendars, provider, execution-open source, strategy/versioned schedule, action coverage, benchmark observations and external flows. It composes existing services; it does not create a new agent/compliance/fill/accounting implementation.
- At each session open, it applies known effective actions, marks the prior session at the first eligible point-in-time cut, applies scheduled investor flows, and submits only orders frozen on an earlier decision cycle. An action that becomes known too late for safe entitlement reconstruction blocks the run. Decisions use the configured timezone-aware post-close timestamp and only provider rows then available.
- Session NAV is persisted only from exact-session closes available by valuation `as_of`; missing bars remain unavailable. End-of-window orders are explicitly unavailable instead of being delayed beyond the run.
- Run artifacts include the run/mandate/config/instruments, schedule and cost/liquidity assumptions, input hashes, action-ledger hash, all agent reports/proposals/compliance, execution outcomes, hash-linked ledger events, analytics/provenance and completion/blocking status. Canonical serialization and stable IDs are deterministic.
- Historical bars are blocked before simulation without explicit permission confirmation and hashes. Action coverage defaults incomplete; the existing sourced-event and ITC Hotels/de-merger gates remain active. Synthetic fixtures carry a synthetic classification and non-performance warning.
- Tests independently reconcile the fixture's 794,905 paise turnover, 1,200 paise fees plus slippage, 204,300 paise final cash, 50/31 share holdings, 998,800 paise NAV and −0.12% TWR. Full suite: **229 passed, 0 failed**; `compileall` and base CLI smoke passed.

## Phase 7B.4 — realized-NAV performance analytics

- Added `src/atlas/backtest/analytics.py` and 14 independent regression tests in `tests/test_backtest_analytics.py`.
- Metrics use only available positive ledger NAVs on consecutive supplied exchange sessions. A missing/unavailable NAV or cash-flow date without same-session valuation makes the path unavailable; no filling or interpolation occurs.
- Return convention is post-flow: deposits are removed from period proceeds; withdrawals are added back; opening and terminal post-flow NAVs absorb endpoint flows. Trades and dividend receipts are not external client flows.
- Every metric is `AVAILABLE`, `UNAVAILABLE` or `RESTRICTED`, with reason/method/configuration/count/date range/benchmark/excluded sessions/provenance. No assumptions for risk-free rate, MAR, annualization or VaR confidence are implicit.
- TRI comparison is separately identified and primary. PR returns are reported separately and never substitute for TRI. Benchmark return intervals require adjacent supplied sessions and exact common eligible dates.
- Total-return accounting defaults to `UNAVAILABLE`; callers must pass an explicit eligibility result. Incomplete corporate actions restrict return and TRI-comparison claims.
- Full suite: **217 passed**; Python compilation passed. No backtest loop was run and no market data files were changed.

## Phase 0 deliverables

- `notes/REFERENCE_ANALYSIS.md` — reference comparison, reusable patterns, limitations and provenance.
- `docs/ARCHITECTURE.md` — boundaries, contracts, execution lifecycle and roadmap.
- `docs/DECISIONS.md` — initial design choices and unresolved research items.
- `PROGRESS.md` — this checkpoint.
- `src/atlas/` — package, money primitives, domain contracts, config loader, client generator, logging and CLI.
- `config/settings.yaml` — initial illustrative risk profiles and synthetic instrument metadata.
- `atlas/tests/` — unit tests for financial primitives, models, configuration and deterministic client generation.
- `atlas/pyproject.toml`, `atlas/README.md` — package metadata and run instructions.
- `TEST_REPORT.md` — Phase 1 verification evidence and limitations.
- `src/atlas/market_data/` — observation/series models, provider protocol, validation, in-memory PIT store and seeded synthetic provider.
- `atlas/tests/test_market_data.py` — Phase 2 data-quality, provenance, point-in-time and reproducibility tests.
- `notes/MARKET_DATA_SOURCES.md` — official NSE, RBI and AMFI source/access review; no historical data retrieved.
- `src/atlas/agents/` — six read-only proposal-layer agents and shared lineage/valuation helpers.
- `atlas/tests/test_agents.py` — Phase 3 constraints, provenance, point-in-time, reproducibility, fallback, and non-mutation tests.
- `docs/ARCHITECTURE.md` — Phase 3 workflow and actual Indian historical-source integration requirements before Phase 7.
- `src/atlas/compliance/` — validated rules, cost model, turnover events, structured decisions, projections and post-trade checks.
- `config/compliance_rules.yaml` — versioned illustrative limits and cost assumptions.
- `atlas/COMPLIANCE.md` — rule catalog, formulas, remediation, costs and batch policy.
- `atlas/tests/test_compliance.py` — focused, integration and adversarial compliance tests.
- `config/settings.yaml` — expanded to five synthetic equities and five sovereign fixed-income definitions.
- `AGENTS.md` — workspace-level ATLAS contribution and phase-boundary guidance.
- `src/atlas/execution/` — broker simulator, SQLite state repository, turnover reservation lifecycle and sole portfolio mutation service.
- `atlas/tests/test_execution.py` — execution, idempotency, rollback, replay, ledger integrity, turnover and concurrency integration tests.
- `docs/EXECUTION.md` — persistence schema, transaction lifecycle, ledger/replay semantics and limitations.
- `src/atlas/risk/` — validated-observation analytics, unavailable metric contracts, exposures, cash-flow-aware TWR/XIRR and configurable deduplicated alerts.
- `src/atlas/audit/` — independent query-only raw-ledger hash verification, reconstruction, accounting reconciliation and structured findings.
- `config/risk_rules.yaml` — versioned illustrative monitoring thresholds.
- `docs/RISK.md`, `docs/AUDIT.md` — formulas, assumptions, invariants, limitations and CLI usage.
- `atlas/tests/test_risk_audit.py` — risk formula, cash-flow, provenance, threshold and adversarial audit tests.
- `atlas/tests/test_cli_maintenance.py` — deterministic fresh-as-of agent demo, successful compliance-gated simulation and audit, and timezone-required CLI input.
- `src/atlas/market_data/historical.py` — local-file importers and provider for NSE CM-UDiFF, Nifty PR/TR, AMFI NAVAll and RBI DBIE exports.
- `src/atlas/market_data/nse_equity.py` — exact 11-symbol security-wise CSV validation, Nifty PR/TR calendar comparison, per-file hashes, quality report and unadjusted integer-paise import.
- `src/atlas/market_data/corporate_actions.py` and `data/corporate_actions/nse_verified_actions.json` — sourced action ledger, timezone-aware action import and point-in-time share adjustment helper; dividend, split and demerger coverage gaps are explicit.
- `notes/NSE_EQUITY_DATA_QUALITY.json` — per-symbol schema, counts, coverage, exclusions, calendar match, nulls, warnings and SHA-256 report.
- `data/raw/amfi/NAVAll-2026-12-05.txt` — actual official AMFI file retained locally; data and processed files are ignored by version control.
- `data/manifests/` — source hashes, retrieval, license note, coverage and exclusion log.
- `atlas/tests/test_historical_market_data.py` — source schema, exact units, future/duplicate row exclusion, point-in-time availability, RBI timestamp, session-gap, overlap and provenance tests.
- `src/atlas/market_data/bars.py` — immutable OHLCBar and MarketBarProvider contracts, explicit-calendar validation, point-in-time filtering and close adapter.
- `src/atlas/backtest/contracts.py` — minimal BacktestConfig, BacktestRun and BacktestResult contracts; no simulation engine.
- `atlas/tests/test_market_bars.py` — bar eligibility, validation, scalar compatibility and run-contract regressions.
- `src/atlas/backtest/accounting.py` — isolated hash-linked accounting ledger, cash/position movement, corporate-action replay, mark valuation and eligibility checks.
- `atlas/tests/test_backtest_accounting.py` — hand-calculated funding/trade/NAV and sourced-action tests, replay/idempotency and fail-closed data-gap coverage.
- `src/atlas/market_data/corporate_actions.py` — clearer validation error for absent or timezone-naive action availability.
- `src/atlas/backtest/historical_cycle.py` — explicit-as-of six-agent orchestration, compliance pre-check, deterministic IDs, frozen orders and prior-session liquidity limits.
- `src/atlas/backtest/historical_execution.py` — isolated next-session-open provider/adapter, broker-simulator pricing, post-fill compliance and accounting-ledger integration.
- `atlas/tests/test_historical_cycle.py` — decision/fill timing, provenance, compliance, liquidity, partial fills, idempotency and version-conflict regressions.
- `notes/PHASE7_DATA_REPORT.md`, `notes/DATASET_MANIFEST.md` — actual acquisition findings, coverage and prerequisites for Phase 7B.

## Checks

- Phase 7B.5: `python -m pytest -q` — **229 passed, 0 failed**; `python -m compileall -q src tests` — passed; `$env:PYTHONPATH='src'; python -m atlas.cli` — passed and loaded 60 synthetic mandates and 13 instrument definitions.
- Phase 7B.6: `python -m pytest -q` — **246 passed, 0 failed**; `python -m compileall -q src tests` — passed; `$env:PYTHONPATH='src'; python -m atlas.cli` — passed.

- Baseline before NSE equity work: `python -m pytest -q` — 155 passed, 0 failed. Current complete suite: **161 passed, 0 failed**.
- `PYTHONPATH=src python -m atlas.cli` — passed; loaded 60 mandates and 13 synthetic instrument definitions.
- `PYTHONPATH=src python -m atlas.cli --agents-demo` — passed; uses a documented timezone-aware simulation as-of by default (override with `--as-of`), produces 13 synthetic agent orders, executes them through configured compliance and simulation, and receives a VALID independent audit.
- `PYTHONPATH=src python -m atlas.cli --execution-demo` — passed; simulated 10 fills, verified ledger integrity, and matched replayed state.
- `PYTHONPATH=src python -m atlas.cli --risk-demo` — passed; labelled synthetic scenario produces exposure alerts while historical performance metrics remain unavailable.
- `PYTHONPATH=src python -m atlas.cli --audit-demo` — passed; one-client synthetic ledger audited VALID.
- `PYTHONPATH=src python -m atlas.cli --audit-demo --all-clients` — passed; audits all 60 generated demo clients.
- `PYTHONPATH=src python -m atlas.cli --corrupt-ledger-demo` — passed; tampered synthetic ledger reports INVALID.
- `python -m compileall -q src tests` — passed.
- Review regressions cover valuation-point future/naive/duplicate timestamps, mixed offsets, order-independent calculations and immutability; turnover availability and validation; malformed snapshot positions and quantities; extreme statistical prices and valuation amounts; missing/incomplete fill instrument metadata; and SQLite write denial/missing-file non-creation.
- XIRR convention is documented in `docs/RISK.md`; regressions independently verify ±10% annual returns and 21% deposit/withdrawal cases plus endpoint exclusion, strict measurement window, validation and unavailable cases.
- Reference projects remain untouched.
- AMFI actual file import — 14,093 records retained, 399 excluded; full-file validation passed with no remaining stored-record validation issues. AMFI contributes no per-scheme 504-session series.
- `python -m compileall -q src tests` — passed.
- All prior CLI demonstrations passed: base CLI, agents demo, execution demo, risk demo, single-client audit, all-client audit and deliberate ledger-corruption demo. Historical validation CLI passed on all 14,093 retained AMFI observations.
- Phase 7A NSE integration CLI imported all six Nifty files separately as PR/TRI and all 11 security-wise files. `--validate-nse-equity-dir`, `--validate-historical-data`, `--data-report`, and `--instrument-eligibility` passed. `compileall` passed.
- Phase 7B.1 baseline: **161 passed**. Focused bar tests: **15 passed**. Full-suite and compilation results are recorded in `TEST_REPORT.md`.
- Phase 7B.2: full suite **193 passed, 0 failed**; `python -m compileall -q src tests` passed. SHA-256 comparison across all 48 raw and processed data files found **0 changes**.
- Phase 7B.3: `python -m pytest -q` — **203 passed, 0 failed**; `python -m compileall -q src tests` passed. SHA-256 comparison across all 48 raw and processed files against the Phase 7B.1 snapshot found **0 changes**.

## Outstanding risks

- No RBI series has been selected. NSE/Nifty data are locally present and overlap for 745 sessions, but the supplied file acquisition/usage agreements are absent from the workspace, so permitted intended use is unverified.
- AMFI NAVAll is a cross-sectional latest-NAV report: global date bounds are not a continuous time series. One observation per scheme is insufficient for a backtest.
- The synthetic generator supports independent streams and non-overlapping configured pair correlations; it is an educational process, not a calibrated market model.
- Missing-session validation requires callers to provide the applicable explicit trading calendar; this phase does not source holiday calendars.
- Statutory cost schedules remain unverified; current transaction-cost and slippage values are generic educational assumptions.
- The broker is a deterministic in-process simulator, not an exchange or brokerage integration.
- Risk return series use historical-only input and current-position weights; without historical holdings snapshots this is an approximation, not a true historical account performance series.
- Alert cooldown state is in-memory; it resets when the monitor process restarts.
- The independent auditor detects inconsistencies but cannot defend against privileged wholesale database rewriting and recomputation of the entire hash chain.
- Agent CLI demo observations and fills are synthetic scenarios only; the demo uses a small latest-mark set for a clear as-of proposal and does not establish actual market history or predictive performance.
- AMFI, NSE security-wise and Nifty PR/TR files have been exercised against actual supplied source files; RBI remains fixture-only. Corporate-action completeness and source release timing require additional verification before a backtest.
- NSE security-wise and Nifty PR/TR files were validated against their actual CSV schemas. Each stock had 745 EQ rows, no duplicate dates or invalid numeric/OHLC records, and exactly matched the separate 745-session PR and TRI calendars. Four sourced share/dividend action events are recorded; complete dividend/split coverage is still absent.
- Imported 8,195 EQ rows across 11 stocks and logged all 91 non-EQ source rows as exclusions. Raw and processed SHA-256 values are present in manifests.
- NSE and Nifty source files are locally imported with per-file SHA-256, integer-paise stock closes, unadjusted quotes, and raw row provenance. Point-in-time availability for EOD stock rows is conservatively inferred as 09:15 IST on the next supplied Nifty session; the last row is withheld because no next session is included.
- Current `--data-report` finds 11 NSE equities and both Nifty series, with 745 observed overlapping calendar sessions per equity/benchmark pair (504-session threshold met for coverage, subject to unresolved total-return and use-right blockers).
- Current NSE and Nifty data terms indicate subscription/contract controls and restrict redistribution absent agreement. No permission to publish raw or processed market data is assumed; all raw and processed data stay under ignored `data/` paths.

## Exact next task

Phase 10 — final integration and competition demonstration. Do not begin without separate approval. Historical performance readiness remains blocked by rights, run hash pins, action coverage and ITC Hotels valuation.
