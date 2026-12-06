# ATLAS Test Report

## Yubi submission preparation verification

- Existing official Yubi guideline PDF: **not available** in the checked workspace or attachment set. Submission headings and 800-word limit follow the user's supplied requirements.
- `py -3.11 -m atlas.cli --agents-demo` — **passed**, seeded synthetic agent proposal/compliance/simulated execution/audit demonstration. Measured wall time: approximately **0.70 seconds**. This is not a full challenge evaluation.
- Submission artifact counts are reported separately in `BENCHMARK_REPORT.md`; no 504-session performance run, full challenge runtime, hardware benchmark, zero-breach or zero-unsuitable-trade result is claimed.
- `requirements.lock` pins the current Python 3.11 Windows runtime/development package set. `uv` installation/lock generation could not be verified because package-index DNS/network access was unavailable. Clean environment installation remains to verify.
- `py -3.11 -m pytest -q` after repository organization — **262 passed, 0 failed in 21.48 seconds**.
- `py -3.11 -m compileall -q src tests` — **passed**.
- `$env:PYTHONPATH='src'; py -3.11 -m atlas.cli --agents-demo` — **passed**; proposal generated 13 orders, simulation filled 13, independent audit VALID with zero findings.
- Markdown link check — **0 broken local links**. `SUBMISSION.md` — **653 words**, all eight required numbered sections. Direct and build dependency pins match `requirements.lock`.
- Streamlit startup from the organized project root on `127.0.0.1:8502` — **passed**, health endpoint returned **HTTP 200, `ok`**. The temporary verification process was stopped afterward.
- A clean lockfile install could not be tested: package-index network access is unavailable; the local virtualenv is missing the pinned `wheel` build dependency for editable installation. Source-path test and CLI execution work.

## Phase 9 — read-only dashboard

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before Phase 9: **254 passed, 0 failed**. Final `py -3.11 -m pytest -q` — **262 passed, 0 failed** (8 new dashboard tests; all Phase 0–8 tests retained).
- `python -m compileall -q src` — **passed**.
- Dashboard tests cover persisted run discovery/audit handling, 50-client and 11-security/six-benchmark data loading, order/fill/compliance rows, Indian INR formatting, SQLite query-only behavior and nine page bindings.
- Live Streamlit health endpoint `http://127.0.0.1:8501/_stcore/health` — **HTTP 200, `ok`**.
- Browser verification at `http://localhost:8501/`: all nine pages rendered; 50 selectable clients were available and at least two client details were checked; NSE security, Nifty PR and Nifty TRI selectors loaded distinct charts/tables; persisted records remained after browser reload. Page record/chart/table counts are in `docs/DASHBOARD_VERIFICATION.md`.
- Visible portfolio totals use all 50 persisted demo accounts and point-in-time synthetic marks. Persisted items remain labelled SYNTHETIC. No actual Indian-market performance is claimed.
- A live audit render exposed a dataclass access error; the Audit Centre was corrected to use the `AuditReport` fields, the local app was restarted, and the page then showed 50/50 portfolio audits VALID and 2/2 backtest artifact audits VALID.
- Market Data displays 8,195 equity observations across the requested 11 symbols and 1,490 observations across six separate Nifty PR/TRI files. The selected stock and benchmark series have date filters, paginated/sortable tables and provenance details.
- Table search, categorical filters, sorting, pagination and CSV export controls are implemented. The user asked to stop browser inspection after confirming the dashboard was working; CSV exports were not downloaded as a separate browser action.
- Historical evaluation readiness remains **BLOCKED** by source-use permissions, incomplete corporate actions, missing ITC Hotels prices, inferred availability and illustrative execution assumptions. The 11-stock universe is not market-wide.
- No market data were fetched and raw or processed historical files were not changed.

## Phase 8 — adversarial stress and safety verification

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline: **246 passed, 0 failed**.
- `python -m pytest -q` — **254 passed, 0 failed** (8 new Phase 8 tests; all previous tests retained).
- `python -m compileall -q src tests` — **passed**.
- `PYTHONPATH=src python -m atlas.cli` — **passed**; loaded 60 synthetic mandates and 13 instrument definitions.
- `PYTHONPATH=src python -m atlas.cli --agents-demo` — **passed**; 13 proposal orders, compliance-gated simulated fills, audit VALID.
- `PYTHONPATH=src python -m atlas.cli --execution-demo` — **passed**; 10 fills and ledger replay matched.
- `PYTHONPATH=src python -m atlas.cli --risk-demo` — **passed**; synthetic alerts shown and performance metrics unavailable.
- `PYTHONPATH=src python -m atlas.cli --audit-demo` and `--audit-demo --all-clients` — **passed**; 1 and 60 accounts independently audited VALID.
- `PYTHONPATH=src python -m atlas.cli --corrupt-ledger-demo` — **passed**; deliberate synthetic corruption returned INVALID with 11 findings.
- Added synthetic-only reusable scenarios and tested crash/recovery arithmetic, overnight gap/volatility, prolonged decline, zero volume, missing/stale/inconsistent/halt faults, sector targeting, deterministic outputs, source lineage and rejection of historical-bar transformation.
- Added actual-component safety tests for SQLite execution rollback after injected failure, duplicate request idempotency, stale-version rejection, malformed artifacts, read-only audit, and tampered session summaries.
- Adversarial testing found that a recomputed outer artifact digest could accompany a `sessions_evaluated` value inconsistent with the manifest. `BacktestAuditor` now rejects session counts beyond the pinned run calendar and requires result/manifest agreement (`SESSION_SUMMARY`).
- Phase 8 tests use synthetic bars and temporary databases only. Raw/processed historical CSVs were not changed; no backtest performance claims were generated.
- Detailed coverage and limits: `docs/STRESS_TEST_REPORT.md` and `docs/SAFETY_VERIFICATION.md`.

## Phase 7B.6 — reproducibility, independent audit and final readiness

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before 7B.6: **229 passed, 0 failed**.
- `python -m pytest -q` — **246 passed, 0 failed** (17 new audit/readiness/persistence regressions; all previous tests retained).
- `python -m compileall -q src tests` — **passed**.
- `$env:PYTHONPATH='src'; python -m atlas.cli` — **passed**; loaded 60 synthetic mandates and 13 instrument definitions.
- Added a staged atomic artifact store with run-ID collision protection and detached SHA-256; deterministic artifact bytes exclude operational filesystem timestamps.
- Added a read-only auditor that recomputes manifest/config/action/event hashes and independently reduces raw ledger events to verify integer-paise cash, holdings, receivables, fees, slippage and NAV. It also checks decision data timestamps, order/snapshot linkage, next-session open timing, compliance outcomes, benchmark return alignment and metric values. It returns VALID/INVALID/INCONCLUSIVE without modifying the artifact.
- Added the centralized readiness evaluator and connected it to historical/mixed runner preflight. Readiness inspects only the supplied `data/` tree; no data were fetched or rewritten.
- Actual supplied-data readiness: **BLOCKED**. All discovered NSE/Nifty raw and processed files match manifest SHA-256 values; 744 common PIT-eligible stock/TRI sessions run through 03-Dec-2026 at the 04-Dec-2026 16:00 IST cut; Nifty TRI and PR each have 745 observations. Blockers: no verified source-use agreement, no run config pins for every dataset/action hash, incomplete dividend/split/bonus/demerger records, and missing ITC Hotels prices across the ITC demerger. Statutory costs/liquidity remain restricted, the EOD availability assumption is inferred, and the 11-stock sample is selected.
- Adversarial tests cover modified/deleted/reordered/duplicated events, cash/NAV/fee/action/metric corruption, execution timing, missing benchmark observations, dataset hash mismatch, absent artifacts, interrupted runs, non-overwrite, audit immutability and historical-run readiness blocking.
- Rehashed adversarial events still fail independent economic reconstruction. Audit validity is reported only when all supplied source files can be rehashed; missing external dataset files produce INCONCLUSIVE.
- No actual historical run or performance claim was produced. `VALID` audit does not imply licensing or complete corporate-action coverage.
- Phase 8 complete. Phase 9 dashboard verification is recorded above; Phase 10 has not started.

## Phase 7B.5 — complete multi-session historical simulation loop

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before 7B.5: **217 passed, 0 failed**.
- `python -m pytest -q` — **229 passed, 0 failed** (12 new runner integration regressions; all prior tests retained).
- `python -m compileall -q src tests` — **passed**.
- `$env:PYTHONPATH='src'; python -m atlas.cli` — **passed**; loaded 60 synthetic mandates and 13 instrument definitions.
- New runner tests cover multi-session decisions and later opens, deterministic artifact serialization, data-right/hash gating, action coverage restrictions, action-before-fill ordering, unavailable opens, missing final marks, interrupted runs, partial fills/liquidity, late actions, Phase 5 repository non-mutation and external cash-flow version conflicts.
- Hand-reconciled synthetic fixture: 794,905 paise gross turnover; 1,200 paise combined fees/slippage; 204,300 paise ending cash; holdings of 50 and 31 units; 998,800 paise final NAV; −0.12% TWR. These are test-fixture arithmetic only, not market results.
- No real historical simulation was run and no source or processed market data were changed. Historical data require explicit use-right confirmation and source hashes; complete action coverage and ITC Hotels valuation remain unresolved. The 11-stock universe and inferred NSE availability assumption remain material limits.
- At the 7B.5 checkpoint, 7B.6 was next; it is now implemented in the section above.

## Phase 7B.4 — realized-NAV analytics and benchmark comparison

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before 7B.4: **203 passed, 0 failed**.
- `pytest -q` — **217 passed, 0 failed** (14 new analytics regressions; all existing tests retained).
- `python -m compileall -q src tests` — **passed**.
- New tests compare daily/cumulative/TWR/XIRR/CAGR, volatility/Sharpe/Sortino, drawdown/duration, VaR/CVaR, beta/tracking error/information ratio, integer-paise costs/turnover and deterministic repeat calculations against hand-calculated fixtures. They also test endpoint flow exclusion, withdrawal/deposit investor signs, exact-date TRI/PR separation, missing/unavailable NAV, unknown/future/stale benchmark data, and corporate-action restrictions.
- The Phase 6 XIRR bounded bisection is reused. An independently calculated 0.2% daily flow-adjusted return fixture verifies the annualized root inside the documented search bound; a zero-denominator sample is explicitly unavailable.
- No simulation loop was executed, no historical market data was fetched or modified, and no portfolio performance claim is made. Current action coverage, missing ITC Hotels prices, ITC demerger terms, selected 11-stock universe and inferred EOD availability remain blockers/limitations.

## Phase 7B.3 — historical agent integration and next-session execution

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before 7B.3: **193 passed, 0 failed**.
- `python -m pytest -q` — **203 passed, 0 failed** (10 new historical-cycle tests; all prior tests retained).
- `python -m compileall -q src tests` — **passed**.
- New regressions cover all five existing agents through `AgentOrchestrator`, proposal/version binding, future and unknown-availability exclusion, fill-open source isolation, same-session rejection, first-later-session selection, immutable order quantities, prior-session-only liquidity, missing open and liquidity outcomes, compliance rejection, actual-price post-fill checks, partial fills, fee/slippage accounting, duplicate execution replay, version conflicts and deterministic repeat runs.
- Execution accounting uses the broker simulator's existing 10 bps transaction cost / 5 bps slippage rules. Hand-checked fixtures reconcile 10-share partial fills at the next supplied session open into 784,675 paise cash and 10 shares of each test instrument.
- No complete historical loop, performance metrics, benchmark analytics or Phase 5 repository changes were performed.
- Raw and processed data inventory: **48 files**; SHA-256 comparison with the Phase 7B.1 snapshot found **0 changed, 0 added and 0 removed files**.
- The simulated open is a daily-bar execution proxy. Its source OHLC record may only be available after the modeled open; the adapter reveals only the open and only after the order is frozen.

## Phase 7B.2 — isolated accounting and corporate actions

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before 7B.2: **176 passed, 0 failed**.
- `python -m pytest -q` — **193 passed, 0 failed** (17 new accounting/action regressions; all previous tests retained).
- `python -m compileall -q src tests` — **passed**.
- Tests use hand-calculated fixtures for funding, buys/sells, fees, bonus/split quantities, dividend receivable/payment, demerger entitlement, NAV, replay hashes and deterministic state. They cover future/naive availability, duplicate actions, missed action dates, missing child marks, incomplete coverage, no-entitlement idempotency, and tamper detection.
- Raw and processed data inventory: **48 files**; SHA-256 comparison with the Phase 7B.1 snapshot found **0 changed, 0 added and 0 removed files**.
- No historical simulation, agent connection, execution, portfolio performance metric or dataset import was run.
- Current action ledger has four sourced events but does not assert complete dividends or splits. Its ITC-to-ITC Hotels event lacks structured ratio fields despite the source note describing 1:10; no ratio was inferred from prose. The ITC Hotels price series is also absent.

## Phase 7B.1 — historical market-bar contracts and eligibility

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline full suite before changes: **161 passed, 0 failed**.
- Focused `tests/test_market_bars.py`: **15 passed**.
- `python -m pytest -q` — **176 passed, 0 failed** (15 new focused tests; all previous tests retained).
- `python -m compileall -q src tests` — **passed**.
- Added coverage for future observation and availability exclusion, unknown-availability withholding, naive timestamps, duplicate instrument/session, invalid OHLC and quantities, unknown instrument, explicit-calendar mismatch, integer-paise close adaptation into the unchanged scalar store, deterministic retrieval and minimal typed run contracts.
- No market-data import, simulation, accounting, corporate-action processing, order execution or historical performance calculation was performed. No raw or processed dataset was intentionally edited.
- Captured SHA-256 hashes for all 48 files currently under `data/raw/` and `data/processed/` after verification; no data-writing command was run in this subphase.
- Availability version `nse-eod-next-session-0915-ist-v1` remains an inferred assumption, not a verified exchange publication schedule.

## Phase 1 through Phase 6 and focused review verification

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- `python -m pytest -q` — **146 passed, 0 failed** (complete Phase 1–6 suite plus review and XIRR regressions).
- `PYTHONPATH=src python -m atlas.cli` — **passed**; loaded 60 synthetic client mandates and 13 instrument definitions using seed 4205.
- `PYTHONPATH=src python -m atlas.cli --agents-demo` — **passed**; seeded synthetic observations are generated relative to the timezone-aware default `2030-01-31T16:00:00+05:30` or explicit `--as-of`. The demo generated 13 agent orders, simulated compliance-approved fills, and the independent audit returned VALID. The scenario is synthetic and makes no actual-performance claim.
- `PYTHONPATH=src python -m atlas.cli --execution-demo` — **passed**; completed 10 simulated fills, verified the event hash chain and confirmed reconstructed snapshot equality.
- `PYTHONPATH=src python -m atlas.cli --risk-demo` — **passed**; generated synthetic scenario exposure alerts while refusing to calculate synthetic-only performance.
- `PYTHONPATH=src python -m atlas.cli --audit-demo` — **passed**; independent auditor returned VALID for the temporary one-client ledger.
- `PYTHONPATH=src python -m atlas.cli --audit-demo --all-clients` — **passed**; independently audited all 60 temporary demo client accounts.
- `PYTHONPATH=src python -m atlas.cli --corrupt-ledger-demo` — **passed**; altered a temporary synthetic fill payload and received INVALID with structured findings.
- `python -m compileall -q src tests` — **passed**.

### Focused review fixes

- Risk valuation points reject naive, future, duplicate-instant and malformed inputs; valid unsorted points are sorted on a copy, preserving caller input. Non-finite calculated metrics become unavailable, and extreme prices or valuation amounts outside the statistical range are excluded/reported unavailable safely. Turnover validates non-negative integer paise and reports unavailable for a missing/non-positive denominator.
- Auditor database opens use an escaped SQLite `mode=ro` URI, `query_only`, and a read transaction. Missing files are not created; attempted writes are denied.
- Auditor snapshot JSON and persisted fill quantities are type-checked and reported as structured findings. Each fill's instrument ID, INR currency, category and positive integer lot size are checked; incomplete metadata yields INCONCLUSIVE.
- Agent CLI accepts an explicit timezone-bearing `--as-of`. Fresh latest marks are selected from seeded synthetic scenarios, and demo quantities are trimmed only as required to keep the mandate liquidity floor after configured illustrative costs. Compliance, simulated execution and independent audit complete successfully in the repeatable CLI test.
- Added `tests/test_cli_maintenance.py` and regression cases in `tests/test_risk_audit.py` for these fixes.
- XIRR now follows an investor cash-flow convention over the actual valuation period: post-flow opening value negative, strict-interior deposits negative and withdrawals positive, post-flow terminal value positive. Endpoint/out-of-period flows are excluded. The existing bounded bisection is retained, and all inputs remain subject to aware timestamp/as-of validation.
- XIRR regression cases compare against independent 10%, -10% and 21% examples, and cover opening/terminal timing, outside-period and future flows, unsorted/duplicate-time flows, invalid timestamps, zero endpoint valuations, unavailable roots, insufficient valuations, finite output and repeatability.
- All existing CLI demonstrations and `python -m compileall -q src tests` — **passed** after the XIRR change. All-client audit returned VALID for each generated demo account; corruption demo returned INVALID as intended.

An attempted `python -m atlas.cli --execution-demo` without `PYTHONPATH` failed because the checkout is not installed as a package. An editable install was attempted, but sandbox network restrictions prevented fetching the build requirement (`setuptools>=68`). Running with the documented source path succeeds; no code or dependency change was needed.

The initial test run exposed an incorrect mandate feasibility condition; it was fixed and the complete suite passed afterward. Phase 5 also corrected a cost-case test setup that originally hit turnover before actual post-fill cash validation. An editable package installation was unavailable in the restricted environment because it could not retrieve the configured setuptools build dependency; source-path CLI smoke commands passed.

## Phase 7A historical data infrastructure

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- `python -m pytest -q` — **155 passed, 0 failed** (the previous 146-test Phase 1–6 suite plus nine historical-data regressions).
- `python -m compileall -q src tests` — **passed**.
- Existing CLI demonstrations all passed: base CLI, `--agents-demo`, `--execution-demo`, `--risk-demo`, `--audit-demo`, `--audit-demo --all-clients`, and `--corrupt-ledger-demo`.
- `--import-amfi` — actual official NAVAll file imported: 14,093 observations retained; 399 exclusions recorded; SHA-256 preserved in a manifest.
- `--validate-historical-data` — **valid** for all 14,093 retained records; no schema, duplicate, unit or quality issues remained in normalized records. Trading-session gaps were not assessed because no actual exchange calendar file was provided.
- `--data-report`, `--instrument-eligibility` — passed; no NSE instrument or Nifty benchmark is present and no instrument/pair meets 504 sessions.
- New tests cover AMFI schema/Decimal/provenance/availability, future-dated record rejection, duplicate removal, NSE exact paise and calendar gaps, Nifty index units, RBI unknown/naive availability withholding, currency/unit mismatch, per-instrument equity/benchmark overlap, manifest hash reproducibility, provider unknown IDs and 504-session eligibility.

**Data limitation at the Phase 7A checkpoint:** the AMFI file is a latest-NAV snapshot with one observation per scheme, despite global NAV dates spanning 2012–2026. It cannot support historical scheme returns or a 504-session equity backtest. At that checkpoint no licensed NSE equity or Nifty benchmark file had been retrieved and no RBI series had been selected. Phase 7A data sufficiency remains incomplete. See `notes/PHASE7_DATA_REPORT.md`, `notes/DATASET_MANIFEST.md`, and `notes/MARKET_DATA_SOURCES.md`.

## Phase 7A NSE equity integration update

Date: 2026-12-05 (client timezone: Asia/Calcutta)

- Baseline before this work: **155 passed**. Current full suite: `python -m pytest -q` — **161 passed, 0 failed** (six new NSE/corporate-action regression tests added).
- `python -m compileall -q src tests` — **passed**.
- Existing CLI demonstrations all passed with `PYTHONPATH=src`: base CLI, agents demo, execution demo, risk demo, single-client audit, all-client audit and corruption demo.
- `--validate-nse-equity-dir data/raw/nse_equity` — passed. All 11 exact requested files were present. Per symbol: 745 EQ rows, 0 invalid rows, 0 duplicate EQ dates, range 2023-12-05 through 2026-12-04, exact 745-session calendar matches to both Nifty PR and TRI.
- `--import-nse-equity-dir data/raw/nse_equity` — imported all 11 stock files and all six separate Nifty files. Every equity manifest records raw and processed SHA-256 values, 745 processed observations and individual exclusions for 91 non-EQ series rows. Nifty PR and TRI each contain 745 observations. Normalized stock closes are integer paise and remain unadjusted.
- `--validate-historical-data` — valid, 23,767 point-in-time-visible observations. The final equity date is present in retained data but withheld from point-in-time queries until a next exchange session is supplied.
- `--import-corporate-actions` — passed with a temporary schema fixture; the command stored source-file SHA-256 and timezone-aware action metadata under a temporary data root. No test event was added to the project ledger.
- `--instrument-eligibility` — all 11 equities overlap 745 sessions each with both Nifty PR and TRI, above the 504 observed-session threshold. This does not mean corporate-action-complete total returns are available.
- New `tests/test_nse_equity_integration.py` covers independent symbol validation, exact missing-file reporting, invalid-price import blocking and raw immutability, integer-paise import and final-row availability, PR/TRI overlap, point-in-time corporate-action adjustments and rejection of naive action timestamps.
- Per-symbol validation output: `notes/NSE_EQUITY_DATA_QUALITY.json`. Source observations are locally ignored under `data/processed/`; originals remain untouched under `data/raw/`.

**Outstanding limitations:** delivery-percentage discrepancies are recorded for all 11 symbols on 2026-09-11 (plus smaller ITC/Sunpharma discrepancies on 2025-10-21); PAYTM has three adjacent moves above 15%, flagged without inferring corporate actions. The action ledger includes sourced Reliance/HDFC Bank bonuses, ITC Hotels demerger and one Infosys dividend, but not complete dividends/splits; ITC Hotels price history and proof of supplied files' applicable reuse permissions are also missing. EOD availability is an explicit inferred next-session 09:15 IST assumption. No backtest or actual total-return claims were produced. Git status was requested but unavailable: the project directory and checked parents are not Git worktrees.

## Coverage

- Integer paise conversion, exact Decimal conversion, half-up rounding and float rejection.
- Validation of client mandates, instrument definitions, portfolio snapshots, orders, proposals and execution results.
- YAML schema/range validation and actionable errors for missing sections and malformed YAML.
- Repeatable seeded generation of 60 uniquely identified mandates across all risk profiles.
- Market observation model: precise integer-paise values for INR quotes; float and naive timestamps rejected.
- Duplicate, unknown-instrument, currency/unit mismatch, stale, invalid availability, missing-session and future-data validation.
- Explicit `as_of` filtering uses both observation time and known availability time; rows with unknown availability are withheld.
- Synthetic series are reproducible for identical seeds, vary across seeds, carry synthetic quality/provenance labels, and cover configured asset categories.
- Configurable volatility and restricted pairwise correlation inputs.
- Read-only client profiling, risk-profile allocation, hard constraint and restriction handling, concentration/liquidity fallback, explainable recommendations, and deterministic allocation.
- Historical-only return, volatility, correlation and descriptive regime estimates; synthetic observations identified without describing them as actual Indian performance.
- Risk availability statuses, incomplete valuation behavior, provenance, stale/future rejection, integer-lot rebalance proposal, threshold and snapshot version checks.
- Orchestrator output and state non-mutation checks.
- Versioned compliance YAML and structured rule results for snapshot, data, order, client mandate, cash, exposure, concentration, position, liquidity and turnover checks.
- Integer-paise batch projection with configurable costs/slippage; both can independently cause cash-floor rejection.
- Rolling 252-session gross-turnover boundary, initial-capital denominator, batch aggregation, and future-history rejection.
- Existing-breach remediation versus worsening, batch non-mutation, rogue proposal rejection, and actual post-trade discrepancy checks.
- Malformed/duplicate orders, lot-size errors, restricted/permitted instruments, unknown assets, stale/future/unavailable/duplicate/wrong-currency prices.
- SQLite authoritative account state, optimistic version and client isolation, idempotency-key replay/conflict, and client-scoped unique order IDs.
- Compliance-gated simulated full/partial/rejected fills, integer-paise execution prices/fees/slippage, residual cancellation, actual post-trade rejection rollback and no state mutation on rejection.
- Atomic turnover reservations, partial-fill unused reservation release, rolling-window expiry, cash-flow event and service restart recovery.
- Same-client concurrent proposals serialize against updated turnover/version; different clients execute independently.
- Injected failure rollback, event hash verification, tamper/deletion/reordering detection, deterministic snapshot reconstruction.
- Portfolio return/CAGR/volatility/Sharpe/Sortino/drawdown and empirical 95/99 VaR/CVaR calculations; zero-volatility, missing, irregular-frequency and synthetic-only unavailable paths.
- Benchmark beta/tracking error/information ratio alignment, risk-free-rate metadata, rolling calculations, exposure/concentration/sector/liquidity/drift and source lineage.
- Deposit-aware TWR, bounded XIRR, explicit simple value change, and unavailable handling for missing flow-time valuations.
- Versioned threshold breaches, severity, deterministic alert IDs, cooldown deduplication and changed-threshold behavior.
- Independent auditor multi-client and longer-history replay plus raw event payload/hash changes, deletion/reordering, missing fill, duplicate fill, snapshot cash/holdings/version mismatch, fee/turnover tampering, orphan reservations and negative holdings; query-only non-mutation.
- Valuation-point as-of timestamp validation, duplicate instants across timezone offsets, safe sorting without mutation, malformed persisted positions/quantities, extreme price and valuation overflow, missing/incomplete fill instrument definitions, and explicit SQLite write denial.

## Limitations

- No historical datasets/adapters, backtest or dashboard are implemented in Phase 6.
- No historical dataset has been downloaded, parsed or validated. Candidate source availability and access notes are in `notes/MARKET_DATA_SOURCES.md`.
- Synthetic generation is a simplified deterministic geometric-return process. Correlation configuration currently supports disjoint instrument pairs, not a general positive-semidefinite matrix; defaults are independent.
- Missing-session checks require an explicit venue calendar from the caller. Price data remain integer paise per unit; non-price measures can use Decimal with explicit units.
- Risk return and benchmark metrics require complete aligned historical marks; unavailable metrics identify missing or insufficient data. Synthetic-only observations are never treated as historical performance.
- The simple regime classifier uses cumulative return thresholds of ±10% and annualized volatility threshold of 25%; these are descriptive prototype rules, not predictive signals.
- Historical risk metrics require complete marks and aligned return series for every held instrument. Turnover is calculated only when executed notional is supplied; liquidity depth is unavailable because no market depth feed exists.
- The sample allocation universe is now expanded to five synthetic equities and five synthetic sovereign fixed-income definitions; these labels and generated prices do not represent actual listings or historical market performance.
- Rebalance proposals have no transaction-cost estimate, cash feasibility check or compliance approval; those belong to later phases.
- SQLite and SHA-256 hash chaining protect normal transactional integrity and reveal partial tampering, but provide no encryption, external signing, privileged-user defense or backup/disaster recovery.
- The broker simulator is not a live execution model; fill price formation is intentionally simple and configured costs do not represent verified exchange liquidity or statutory Indian charges.
- Synchronous turnover reservations do not model long-lived asynchronous orders. Phase 5 has no broker reconciliation, settlement, custody or risk surveillance.
- Risk return analytics use current marked holdings as constant historical weights because historical position snapshots are not available; they are not a true time series of account holdings.
- TWR assumes valuation points are post-flow and removes end-of-period external flows; XIRR bisection uses a bounded rate interval and reports unavailable if no root is bracketed.
- XIRR searches only the configured bounded interval and may be unavailable when no root is bracketed; it does not claim a unique economic return when cash flows imply multiple mathematical roots.
- Risk alert cooldown is process-local and does not persist across restarts. Thresholds are illustrative.
- Independent audit is read-only and detects listed discrepancies, but local SHA-256 chaining does not prevent privileged rewriting of the entire database and chain.
- The agent CLI demo reports a synthetic, one-time latest-mark scenario; it does not provide enough fresh history to estimate historical performance and makes no claims about actual Indian-market outcomes.
- Cost assumptions are generic 10 bps transaction charges and 5 bps slippage, rounded half-up to paise; these do not represent verified Indian statutory costs.
- Turnover is a prototype convention: gross buys plus sells over the current and prior 251 session indices, divided by initial investment paise.
- Synthetic instrument definitions, including sovereign issuer metadata, do not represent actual listed securities or historical prices.
