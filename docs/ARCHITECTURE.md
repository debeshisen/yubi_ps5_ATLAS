# ATLAS Architecture (Phase 0)

## Goals and boundaries

ATLAS is a local modular Python application for simulated Indian-market portfolios. It does not connect to brokerages or place real orders. Agents produce proposals; deterministic compliance and execution services own approval and state mutation. Monetary accounting uses integer paise; quantities use validated integer lots where the instrument requires them. Analytical weights and returns may use decimal or floating-point statistics but never become the source of cash balances.

## Module boundaries

- **Domain (`models`)**: immutable client mandate, instrument, portfolio snapshot, order/proposal, execution, and audit records. Snapshots carry monotonically increasing versions; all monetary fields use paise.
- **Configuration**: validated settings, versioned illustrative compliance rules and transaction-cost schedules. Assumptions are distinct from claims about statutory rates.
- **Market data (`data`)**: provider interface; provenance-bearing observations; validation, stale/missing-data handling, and point-in-time access. Synthetic fallback is explicitly marked and never silently combined with historical observations.
- **Agents (`agents`)**: client profiling, market intelligence, allocation, risk monitoring and rebalancing. They are read-only with respect to accounts and return explainable proposals only.
- **Portfolio construction (`portfolio`)**: deterministic allocation and target-weight calculations with a feasible rule-based fallback; optimization is optional and subordinate to constraints.
- **Compliance (`compliance`)**: pure pre-trade projection and post-trade check. It evaluates rules on a copy of the current authoritative state, including estimated transaction costs/slippage, turnover-window usage, cash, restrictions, lots, concentration, liquidity and mandate limits. It emits rule identifiers and reasons.
- **Compliance (`compliance`) Phase 4 implementation**: `ComplianceEngine.evaluate()` consumes a version-bound proposal, client mandate, snapshot, instruments, point-in-time observations, current trading-session index and caller-supplied turnover events; it returns a batch projection plus structured rule results and reasons. `validate_post_trade()` independently checks a supplied actual state. It never executes, commits, or stores turnover state. Phase 5 execution must serialize the client and reserve/update rolling turnover history atomically.
- **Execution (`execution`)**: sole mutation boundary. Under a per-client lock, compare expected snapshot version, validate proposal and cost projection, simulate fills, re-run compliance on actual fill state, and commit only if every check passes. Rejection/failure leaves account state unchanged and is recorded.
- **Ledger (`ledger`)**: append-only, hash-chained events for initial funding, approvals/rejections, fills and cash flows; replay is the source of reconstructed holdings and cash.
- **Phase 5 execution (`execution`)**: `ExecutionService` is the sole state mutation boundary. It serializes each client, uses SQLite `BEGIN IMMEDIATE` transactions and optimistic versions, checks idempotency/order IDs, runs pre-trade compliance, reserves rolling turnover, obtains deterministic simulator fills, validates actual post-trade state, then atomically commits snapshot, fill/cost events, turnover and result. Any exception rolls back and records a separate failure event. See `EXECUTION.md` for schema and lifecycle.
- **Phase 5 persistence (`execution.repository`)**: SQLite is authoritative for account cash/positions/version, proposal and order idempotency, executed turnover, reservations and append-only per-client hash-linked ledger events. Replayed snapshots are reconstructed from funding, cash-flow and fill events; `verify_ledger()` checks sequence, links, hashes and account head.
- **Audit (`audit`)**: independent ledger replay and integrity/invariant checks; does not use agent-reported account totals as truth.
- **Risk (`risk`)**: return-based risk, drawdown, VaR/CVaR, concentration, drift, liquidity and turnover metrics plus recorded alerts.
- **Phase 6 risk (`risk`)**: `RiskAnalytics` consumes validated as-of observations and returns provenance-bearing available/unavailable metrics; synthetic observations can support labelled scenario valuation but are excluded from historical performance. `RiskMonitor` applies versioned configured thresholds and an in-memory cooldown without placing orders or mutating portfolio state. See `RISK.md`.
- **Phase 6 audit (`audit`)**: `PortfolioAuditor` reads SQLite query-only, reconstructs cash/holdings/version from raw funding, cash-flow and fill events, independently hashes canonical raw event fields, and reconciles account snapshots, turnover, order/proposal results and reservations. It never calls the Phase 5 repository verifier or repairs records. Audit reports distinguish VALID, INVALID and INCONCLUSIVE. See `AUDIT.md`.
- **Historical bars (`market_data.bars`) — Phase 7B.1**: immutable unadjusted integer-paise OHLC bars, a read-only bar-provider protocol, explicit-calendar and instrument/unit validation, and strict observation/availability `as_of` filtering. Unknown availability is withheld; no calendar inference or filling occurs. A close adapter preserves the existing scalar `MarketObservation` interface. NSE EOD next-session 09:15 IST is an explicitly versioned assumption, not source-confirmed.
- **Backtest contracts (`backtest`) — Phase 7B.1**: immutable run/config/result records pin explicit sessions, universe, data hashes, assumption versions and deterministic settings. `NOT_RUN` remains the default run result; approved subphase engines are separate components.
- **Backtest accounting (`backtest.accounting`) — Phase 7B.2**: run-local integer-paise ledger for funding, buys/sells, cash movements, corporate actions, dividend receivables/payments and daily marks. Hash-linked append and replay reconcile each event and NAV. Missing same-session marks produce a recorded `UNAVAILABLE` valuation; total-return coverage and ITC child-price gaps produce explicit eligibility blockers. The ledger is isolated from Phase 5's authoritative SQLite repository.
- **Historical agent cycle (`backtest.historical_cycle`) — Phase 7B.3**: adapts only eligible `OHLCBar` closes to the unchanged scalar market-data provider and calls `AgentOrchestrator.propose()`; that orchestrator invokes client profiling, market intelligence, allocation, risk monitoring and rebalancing. It binds generated proposals/orders to the run-ledger snapshot version, runs pre-trade compliance, and freezes order direction/quantity plus prior-session liquidity limits before execution access.
- **Historical execution (`backtest.historical_execution`) — Phase 7B.3**: a separate open-only source exposes a validated later-session `OHLCBar.open_paise` only after order freeze. The adapter reuses `BrokerSimulator`'s deterministic integer-paise cost/slippage math, validates tentative state with `ComplianceEngine.validate_post_trade()` using effective fill prices, then records approved fills only in the run-scoped accounting ledger. Missing opens, unavailable liquidity, compliance rejection and version conflicts are explicit. The daily-bar open remains an execution proxy; its complete EOD bar may be published later than the simulated open.
- **Persistent artifacts, independent audit and readiness (`backtest.artifacts`, `backtest.audit`, `backtest.readiness`) — Phase 7B.6**: atomically stores each canonical run under a non-overwriting run ID; audits persisted raw events, hashes, ledger economics, timing, compliance, benchmark alignment and metrics without modifying the artifact; and checks supplied dataset manifests, raw/processed hashes, point-in-time overlap, corporate actions, rights evidence and explicit assumptions. Audit validity is separate from licensing and total-return eligibility. The historical runner blocks real-data runs when readiness is absent or blocked. See `TEST_REPORT.md` and `RISK.md`.
- **Dashboard (`dashboard`) — Phase 9**: read-only Streamlit/Plotly application with nine views over persisted Phase 5 SQLite account snapshots, Phase 7B artifacts, independent audit outcomes, configured instruments and local data manifests. SQLite opens query-only; artifacts are hash-verified and audited. It does not invoke agents, compliance mutation, execution, importers or backtest runs. Invalid/inconclusive artifacts do not show performance metrics.
- **Stress (`stress`) — Phase 8**: versioned YAML scenarios transform only caller-supplied synthetic `OHLCBar` fixtures using deterministic integer-paise arithmetic and preserve scenario/source provenance. Missing, stale, inconsistent and halted data are explicit fault/unavailable cases. Historical CSVs are never changed.

## Phase 7B.4 — realized-NAV analytics

`backtest.analytics` reads the isolated ledger's dated `NAVResult` values and events. It does not use Phase 6's current-weight historical approximation. It emits daily post-flow returns and metric contracts with status, reason, methodology, explicit assumptions, count, date range, benchmark identity, excluded sessions and source/hash provenance. The XIRR implementation delegates to Phase 6's investor-sign, bounded-bisection method. Unavailable/non-positive NAV, missing calendar sessions and internal flows without same-session valuations fail closed; there is no interpolation or forward fill.

Nifty 50 TRI is the primary total-return benchmark; Nifty 50 PR is a separate price-return diagnostic. Both require point-in-time eligible observations, exact adjacent supplied calendar sessions for each return and exact shared portfolio/benchmark return dates. PR cannot substitute for TRI. Total-return and TRI-comparison metrics are restricted unless corporate-action eligibility is explicitly `ELIGIBLE`.

## Phase 7B.5 — multi-session run lifecycle

`HistoricalBacktestRunner` composes the existing `HistoricalDecisionEngine`, `HistoricalExecutionAdapter`, `BacktestLedger.process_actions`, `BacktestLedger.value` and `BacktestAnalytics`. It receives explicit per-instrument calendars. At the next session open, eligible prior-session closes are valued before current-session actions and fills, keeping ledger dates and event times chronological. Effective corporate actions are processed before open fills so same-day buyers cannot gain an earlier entitlement; stale snapshot-bound orders then conflict explicitly. Agents still decide only at their configured timezone-aware decision cut, and the execution-open source remains unreachable until those orders are frozen.

The canonical artifact pins strategy/schedule, mandate, instruments, input hashes, action-ledger hash, all decisions/proposals/compliance, order/fill/rejection outcomes, ledger events, daily NAV and analytics. Every runner result is persisted atomically under a run-specific path; a duplicate run ID cannot overwrite an earlier artifact. Historical bars are blocked before simulation unless the central readiness assessment, intended-use review and hashes allow the requested scope. Synthetic fixtures are labeled and do not establish actual Indian-market performance. Independent audit and final readiness are both part of 7B.6.

## Phase 7B.6 — audit and data readiness

`RunArtifactStore` writes deterministic `run.json` bytes and a detached SHA-256 sidecar into a unique hashed run-ID directory. Filesystem timestamps are operational metadata outside the deterministic artifact digest. `BacktestAuditor` reads the persisted artifact, verifies its detached digest and internal manifests/event chain, reconstructs integer-paise cash, holdings, receivables and NAV from raw events, checks actions, fees, execution timing and compliance links, and independently recomputes the realized-NAV/benchmark metrics. `VALID` means those consistency checks passed; it is not evidence of licensing permission, source truth or complete event coverage. Missing raw/processed data files yield `INCONCLUSIVE`; mismatches yield `INVALID`.

`evaluate_historical_readiness()` inspects only the supplied ATLAS `data/` tree, verifies source manifests against raw and processed SHA-256 values, validates point-in-time rows and exact Nifty TRI calendar overlap, and reports use-right, corporate-action, ITC Hotels, cost, liquidity and universe limitations. For the supplied data at the 04-Dec-2026 16:00 IST cut it finds **744** common eligible equity/TRI sessions (the final equity close is withheld), with 745 TRI and PR observations. Readiness is **BLOCKED**: run hash pins are absent, no source-use agreement is verified, action coverage is incomplete, and ITC Hotels prices are missing for the ITC demerger. The selected 11-stock scope and educational cost/open-fill assumptions remain restrictions.

## Core data contracts

- `ClientMandate`: identity, initial capital in paise, objective/profile/horizon, liquidity floor, equity and fixed-income bounds, concentration and turnover limits, allow/restrict lists, rebalance settings.
- `Instrument`: stable ID, Indian-market category, currency, lot size, liquidity classification, issuer/sector and provenance metadata.
- `PortfolioSnapshot`: client ID, version, cash paise, integer positions and valuation timestamp.
- `Proposal`: client ID, expected snapshot version, decision timestamp, orders and agent/reason metadata.
- `ComplianceDecision`: allow/reject, evaluated snapshot version, projected post-cost values, ruleset version and structured violations.
- `ExecutionResult`: status, fills, itemized cost/slippage, resulting version and ledger event references.
- Phase 5 adds explicit proposal and order identifiers for idempotency and execution lineage. Broker fills remain tentative until post-trade compliance passes; rejected and failed proposals do not mutate holdings or cash. The broker only simulates fills, partial quantities, rejects, slippage and fees; it has no network or real order-routing capability.
- `AuditReport`: replayed state, hash/invariant results and structured discrepancies; a failed report is never represented as a valid portfolio.
- **Phase 3 agent contracts:** `ClientProfile`, `MarketAnalysis`, `AllocationProposal`, `RiskAssessment`, `RebalanceProposal`, and `ProposalReport` are immutable output records. Agent inputs reuse `ClientMandate`, `PortfolioSnapshot`, `Instrument`, `MarketObservation`, and `MarketDataProvider`; agents do not own holdings or ledger access.

## Execution lifecycle

1. A point-in-time feed supplies only observations available at decision time.
2. Agents analyze the mandate and state, then emit a version-bound proposal with rationale.
3. Execution serializes by client and rejects a stale version before validation.
4. Pre-trade compliance validates order shape, holdings/cash, restrictions, rolling turnover and the projected post-trade state **including configured costs and slippage**.
5. Broker simulation creates tentative fills/state. Actual post-fill compliance runs against that state.
6. On success, state and hash-chained ledger events commit together; on failure, no fills/state commit and a rejection/failure audit event is appended.
7. Independent replay audits ledger and state; reporting uses audited results. Risk monitoring and auditing are read-only.

## Data and simulation policy

Indian equities, government securities/T-bills, mutual fund NAVs, REITs/InvITs and Indian benchmarks are represented through providers and explicit instrument metadata. External data inclusion requires source, retrieval/provenance, validation and licence review. If reliable data is unavailable, deterministic seeded synthetic series are clearly labelled. A 504-session simulation is a target evaluation horizon, not a claim that synthetic data is historical.

## Phase 3 agent workflow

`AgentOrchestrator.propose(mandate, snapshot, instruments, provider, as_of)` queries only the provider-neutral interface, validates every returned row against the decision timestamp and passes that fixed result to the profiling, market-intelligence, allocation, risk and rebalance agents. The unified report identifies `expected_snapshot_version`, decision time, recommendations, reasons and per-observation provenance. Market return/volatility/correlation/regime estimates use historical observations only; synthetic rows are surfaced as synthetic context and are never described as actual Indian-market performance. Allocation is deterministic and equal-weight within configured categories, subject to mandate caps/floors and instrument availability. Infeasible configurations yield a documented cash-only proposal. Risk metrics that cannot be supported by complete marks or aligned historical returns remain explicitly unavailable. Rebalancing uses integer units/lot sizes and is proposal-only.

## Phase 4 compliance lifecycle

Compliance first validates identity, snapshot version/time, order structure, instrument restrictions and point-in-time marks. It projects the complete order batch using integer quantities/prices and configurable paise-rounded costs/slippage, then evaluates cash, allocation, concentration, position, liquidity and 252-session rolling turnover. Existing portfolio breaches may persist or improve, but directional worsening is rejected; structural safety failures remain hard rejects. A rejected batch never mutates input state. Actual post-trade snapshots are independently checked through `validate_post_trade()`. See `COMPLIANCE.md` for rule IDs and exact prototype formulas. The engine is independent and agents cannot call around it; Phase 5 execution now makes it the approval and commit gate.

## Phase 6 risk and audit

Risk calculations use aligned daily historical close-to-close simple returns, current marked holding weights, 252-session annualization, explicit risk-free/downside targets, empirical nearest-rank loss tails, and stated calendar-span CAGR. Cash-flow-aware time-weighted return removes flows at subperiod ends; money-weighted return is XIRR by bounded bisection. Missing, irregular, synthetic-only and zero-denominator cases are explicitly unavailable where appropriate. Risk rules are versioned YAML and alerts are cooldown-deduplicated per in-memory monitor instance. The audit subsystem independently hashes and replays the raw ledger and reconciles SQLite snapshots and turnover; it is query-only and never repairs state. Detailed formulas/invariants live in `RISK.md` and `AUDIT.md`.

### Phase 7A historical market data

`atlas.market_data.historical` adds standard-library import adapters for owner-supplied NSE CM-UDiFF, Nifty PR/TR CSV, AMFI NAVAll text and RBI DBIE CSV. `HistoricalFileProvider` implements the existing provider contract and filters by both observation time and known availability time; records without an availability timestamp are withheld. Raw files are retained under `data/raw`, normalized JSONL under `data/processed`, and hashes, retrieval details, license notes and exclusions under `data/manifests`. Local raw and normalized files are ignored by version control. No adapter bypasses source access conditions or downloads protected data.

Price units remain explicit: NSE equity closes are exact integer paise, AMFI NAVs are Decimal INR per scheme unit, Nifty levels are Decimal index points, and RBI values use source-declared Decimal units. NSE/Nifty EOD and AMFI NAV availability defaults are inferred cutoffs marked in provenance; source-specific release timestamps must replace these assumptions before any backtest. RBI rows without explicit timezone-aware publication timestamps are withheld. Weekdays are never assumed to be trading sessions; gap detection requires an explicit supplied exchange calendar. The AMFI NAVAll report is a latest-NAV snapshot, not continuous per-scheme history; AMFI therefore has zero schemes with 504 sessions. Separately, the supplied NSE equities and Nifty PR/TR each have 745 overlapping sessions, but use rights and complete corporate-action coverage are unresolved.

The Phase 7B.6 readiness evaluator confirms 744 point-in-time common equity/TRI sessions in the supplied files, but blocks real historical performance until intended-use rights and run-level source hashes are verified, corporate-action coverage is complete, ITC Hotels child values are available for ITC entitlements, and the inferred EOD availability timing is resolved or explicitly accepted for the intended test. More AMFI history is required for continuous per-scheme evaluation; RBI series still need a named table/series, units, revisions and release time. See `../notes/MARKET_DATA_SOURCES.md` and `../notes/PHASE7_DATA_REPORT.md`.

#### NSE security-wise equity feed update

`atlas.market_data.nse_equity` validates the exact expected files for RELIANCE, TCS, HDFCBANK, ITC, LT, BHARTIARTL, MARUTI, SUNPHARMA, ICICIBANK, INFY and PAYTM. It selects ordinary `EQ` rows, compares their dates independently to actual Nifty PR and TRI calendars, and writes a symbol-level validation JSON. Imported close values are integer paise, unadjusted, and retain raw-file hash, original row, OHLC and quantity provenance. Since these security-wise files contain no row publication timestamp, availability is conservatively inferred as 09:15 IST on the next supplied Nifty session; the final session is unavailable until a next session is supplied.

`atlas.market_data.corporate_actions` supports evidence-bearing, timezone-aware bonus/split/dividend/demerger rows and point-in-time share-price factors. The checked-in local ledger includes verified Reliance and HDFC Bank bonuses plus the ITC Hotels demerger, but explicitly marks dividend/split coverage incomplete. ITC Hotels price history is absent. No price adjustment is baked into the imported observations. Price-only equity data are not complete total return data, and return evaluation must wait on action completeness and approved source usage.

## Implementation roadmap

1. **Phase 1:** package foundation, domain models, validated configuration, 50 seeded synthetic mandates and run skeleton.
2. **Phase 2:** provider contract, provenance-aware validation, point-in-time feed and labelled synthetic fallback.
3. **Phase 3:** explainable allocation and market/risk proposal agents.
4. **Phase 4:** deterministic rules engine with cost-aware projection and turnover window (implemented; see `COMPLIANCE.md`).
5. **Phase 5:** serialized version-aware execution, costs, ledger and reconstruction.
6. **Phase 6:** risk metrics/alerts and independent auditor.
7. **Phase 7A:** historical-source investigation, permitted local-file importers, provenance manifests and point-in-time validation (implemented; historical equity/benchmark coverage incomplete).
8. **Phase 7B:** market-bar contracts (7B.1), isolated accounting/actions (7B.2), agent/execution integration (7B.3), analytics (7B.4), chronological runner (7B.5), and reproducibility, independent audit and final readiness gate (7B.6) are implemented. Actual historical runs remain blocked by data-use, action-coverage, child-price and hash-pin limitations.
9. **Phase 8:** adversarial/stress scenarios and safety verification (implemented; see `STRESS_TEST_REPORT.md`).
10. **Phase 9:** Streamlit and Plotly dashboard over audited backend results (implemented; see `DASHBOARD.md`).
11. **Phase 10:** final integration and competition demonstration.

## Phase 8 — adversarial and stress verification

`atlas.stress` loads a versioned synthetic-only stress plan and transforms validated OHLC fixtures deterministically. Tests exercise the actual market-bar provider, isolated historical runner/ledger/execution path, compliance-gated Phase 5 `ExecutionService` using temporary SQLite state, and independent artifact auditor. A detected audit gap now causes `BacktestAuditor` to validate `sessions_evaluated` against the persisted manifest summary and pinned calendar. Audit remains read-only. Brokerage/exchange networking is absent.

## Phase 9 — dashboard

`atlas.dashboard` provides overview, client portfolios, agent activity, compliance, execution, risk, backtesting, audit and market-readiness pages. `DashboardDataAccess` reads SQLite accounts through `mode=ro` plus `PRAGMA query_only`, discovers only persisted run artifacts, verifies artifact hashes and computes the existing independent audit report. Metrics and curves render only when that report is `VALID`; historical and synthetic labels remain visible. Manifest/raw/processed hashes are checked locally. Current historical readiness blockers are displayed prominently; the dashboard neither runs a backtest nor mutates state. See `DASHBOARD.md`.

## Attribution

The design selectively adapts ideas observed in the supplied references: the integer-paise and serialized compliance-gate pattern from Ganesh; client/agent separation and dashboard organization from WealthPilot; and the 504-session orchestration framing from Hemanth. ATLAS will implement its own integrated code and cost-aware state lifecycle.
