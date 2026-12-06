# ATLAS Phase 7B — Historical Backtest Design

**Status:** approved architecture. Phase 7B.1–7B.6 implementation is complete in bounded subphases. Actual historical performance remains gated by verified data-use permission, point-in-time eligibility, run hash pins and complete corporate-action coverage; no performance claim is made by this design.

## 1. Scope and architecture

Add a deterministic `atlas.backtest` runner within the existing modular monolith. Keep the provider, domain, agents, compliance, execution, risk, and audit boundaries. The run owns an isolated simulated account and run ledger; it never writes to a real account or invokes live order routing.

For each scheduled decision, reuse the existing six agent components through `AgentOrchestrator.propose(mandate, snapshot, instruments, provider, as_of=...)`: client profiling, market intelligence, portfolio allocation, risk monitoring, rebalancing, and orchestration. Agents remain proposal-only. Preserve their expected snapshot version, explanations, and observation provenance. Use deterministic configured allocations and rebalance thresholds; do not add an optimizer or predictive claims.

Reuse the existing mandate, portfolio, order, proposal, compliance, risk, cost-model and audit contracts where they fit. Add only a bar-level market-data contract and the historical run/execution adapter needed to distinguish decision marks from later fills. The current `RiskAnalytics` portfolio return path applies current weights to historical prices; it is explicitly an approximation, so Phase 7B must calculate portfolio metrics from the simulated daily NAV path instead of treating that approximation as realized backtest returns.

## 2. Bar data and point-in-time rules

Add an immutable `OHLCBar`/`MarketBarProvider` contract alongside, not in place of, `MarketObservation`/`MarketDataProvider`. A bar carries instrument ID, exchange session/date, observed and availability timestamps, integer-paise open/high/low/close, integer volume/trades/deliverable quantity, currency and units, source/kind, raw file SHA-256 and row provenance, and quality flags. Validate positive paise prices, OHLC ordering, non-negative integer quantities, known instruments, unique instrument/session keys, timezone-aware timestamps, and explicit calendar membership. Convert a validated close to the existing scalar observation when agents need the current close-only interface.

Every agent query uses an explicit timezone-aware `as_of`. The provider returns only rows whose observation and availability timestamps are both no later than `as_of`; rows with unknown availability are withheld. No weekday calendar inference, filling, forward-filling, or future-event use is permitted. The backtest records the precise data cut used for every proposal.

For cross-instrument features and benchmark comparisons, align observations on the same exchange session. Do not combine a newer Nifty close with an older stock close as though they were simultaneous; use the latest common eligible session or report the statistic unavailable. Enforce configured maximum data age for marks and proposals.

**Decision/execution ordering:** decisions run after the market close at the configured decision time. Under the current conservative NSE EOD assumption, a session's close becomes available at 09:15 IST on the next supplied session. Thus a decision after that next session's close may use the prior session's close; it cannot use that decision session's not-yet-available close. Submit orders only after the decision. Fill at the open of the first eligible exchange session strictly later than the decision timestamp (normally the following session's open). The execution adapter receives that open only after the order is fixed. Same-session open/high/low/close/volume must not affect the decision or order quantity. Later-session high/low/close and total volume are available only for end-of-session marking or diagnostics, never to revise the earlier fill.

The 09:15 availability is inferred, not source-confirmed. Confirm the actual provider publication schedule before implementation or retain it as an explicit, versioned assumption with sensitivity analysis. Daily OHLC does not prove an achievable opening fill; report this as an execution proxy, not tick-level replay.

## 3. Portfolio accounting and corporate actions

At initialization, fund the isolated run with integer-paise initial capital. Track integer quantities and integer-paise cash, execution price, gross notional, fees, slippage, receivables, and corporate-action movements. Mark positions at validated daily closes only after those closes are available. Reconcile each event and daily NAV as:

`NAV_paise = cash_paise + Σ(quantity × close_paise) + recognized receivables_paise`.

Round fees using the existing paise rules. Orders use integer quantities and the existing lot-size rules. Pre-trade checks use decision-time marks; post-fill compliance repeats against the actual later-session fill price and resulting cash/positions before committing to the simulated run state.

Keep raw unadjusted closes and apply each verified event once. Bonus/split events change share quantities on their effective date. Dividends create a dated entitlement/receivable under the sourced ex-date/record-date rule and settle into cash on the payment date; do not also use a dividend-adjusted close. Demergers create the child holding and its value only when both entitlement terms and child prices are available. Each event must have an aware `available_at`, effective/ex date, source, and provenance; it cannot influence earlier decisions.

**ITC is a blocking data gap for full-universe results.** The 11 supplied files include ITC but no ITC Hotels prices, despite the sourced demerger entitlement. Do not estimate child value or silently adjust ITC. Either block a run/metric that holds ITC across the demerger, or label affected NAV and returns unavailable. Excluding ITC or starting after the event is a separately identified 10-stock/subperiod scenario; it must not be presented as the requested complete 11-stock, 504-session result. Complete sourced dividend/split coverage is also missing, so price-only results cannot be labeled total return.

## 4. Orders, costs and liquidity assumptions

Generate orders from the agents' target and current simulated snapshot. Keep existing compliance checks and version binding. Use the existing illustrative `educational-cost-v1` baseline (10 bps transaction costs and 5 bps slippage) only as a versioned prototype assumption; it is not a verified Indian statutory schedule. Apply the same integer-paise fee/slippage calculations as the broker simulator, record each component, and include a zero-cost sensitivity run.

Use prior-session data available at decision time for liquidity estimates, such as configurable trailing average traded value/volume and a maximum participation limit. Never use the execution session's full-day volume to decide a fill that occurs at that session's open. If the source lacks sufficient trailing data, report the liquidity constraint unavailable or decline the order under an explicit rule. Daily bars cannot model queue priority, auction impact, intraday participation, circuit limits, partial fills from order-book depth, taxes/levies not verified, or settlement failure; list these as assumptions/limitations.

## 5. NAV and performance measures

Persist a daily, dated NAV series and external cash flows. For flows, preserve the established post-flow valuation convention and reuse Phase 6 TWR/XIRR calculations where valid: TWR links flow-adjusted subperiod returns; XIRR uses a negative opening post-flow value, negative intermediate investor deposits, positive withdrawals, and a positive terminal post-flow value. Opening/terminal flows are not counted twice. Do not treat trades or dividends as external client deposits; dividend entitlement and receipt are portfolio accounting events.

Calculate performance from realized NAV returns (not static current holdings):

- Daily NAV and daily simple return; TWR over the run, with external flows removed.
- XIRR from dated investor flows and endpoint NAV, using the existing bounded solver and unavailable reasons.
- CAGR from compounded NAV return and elapsed calendar time.
- Annualized volatility and Sharpe/Sortino using existing Phase 6 definitions, 252 sessions/year, explicit risk-free/downside assumptions, and unavailable states for insufficient samples or zero denominators.
- Maximum drawdown from the NAV wealth path, including the initial value.
- Benchmark return, beta, tracking error and information ratio only on exact common session dates with valid availability and adequate observations.

Reuse Phase 6 formulas and result/provenance conventions, but provide an API over realized NAV return series rather than calling the current-position-weight portfolio approximation. Missing or incomplete marks, actions, cash flows, or benchmark sessions make dependent metrics unavailable; never interpolate to manufacture completeness.

## 6. Benchmark policy

Use Nifty 50 TRI as the primary equity total-return comparator. Keep Nifty 50 PR separately available as a price-return diagnostic; never substitute PR for TRI. Align portfolio and benchmark returns by actual common exchange sessions and report the overlap count, date bounds, source hashes, and excluded sessions. No benchmark result is valid if coverage, availability, or licensing prevents a defensible comparison.

The test universe is exactly the 11 supplied symbols: RELIANCE, TCS, HDFCBANK, ITC, LT, BHARTIARTL, MARUTI, SUNPHARMA, ICICIBANK, INFY, and PAYTM. The supplied 745-session calendars exceed the 504-session threshold, but only 744 equity rows are currently point-in-time visible because the last session lacks a known following availability session. This fixed, selected set is not the Nifty constituent history or the Indian equity market; do not claim market-wide generalisation, and disclose selection/survivorship and concentration limitations.

## 7. Reproducibility and audit

Every run artifact pins the code/config version, client mandate, decision/rebalance schedule, seed if used, calendar, raw and processed hashes for equity/PR/TRI, corporate-action ledger hash, availability assumptions, cost/liquidity settings, and exact run window. Stable ordering and deterministic rules must make identical inputs produce identical orders, fills, NAVs, metrics, and event hashes. Store proposal, decision-time data lineage, execution session/open, costs, action/entitlement, daily valuation, external flow, and rejection events in a run-scoped append-only hash chain.

The audit independently replays events and verifies cash, integer positions, fees, receivables, corporate actions, NAV arithmetic, run configuration/data hashes, and event-chain continuity. A discrepancy or missing input yields `INVALID`/`INCONCLUSIVE`, never an auto-repair. Historical runs must not mutate the Phase 5 client repository.

## 8. Implementation subphases and acceptance gates

1. **7B.1 — Contracts and eligibility:** add bar/provider and run/config/result contracts; validate supplied bar and action data. Accept only aware timestamps, unique sessions, valid integer-paise OHLC, correct instrument IDs, and explicit source/calendar provenance. Demonstrate strict as-of exclusion and unknown-availability withholding.
2. **7B.2 — Accounting and actions:** build isolated run state, daily NAV, event accounting, and sourced action application. Accept integer-paise reconciliation after each event, no double-counting, deterministic replay, and explicit unavailable/blocking outcomes for incomplete dividends and ITC Hotels.
3. **7B.3 — Agent loop and later-session execution:** connect the existing orchestrator and agents to the point-in-time close provider; generate version-bound proposals; execute only at a strictly later eligible session open. Accept tests proving decisions cannot see the fill bar, same-session execution is rejected, and quantities/costs/cash pass compliance before and after fills.
4. **7B.4 — Metrics and TRI comparison:** compute daily NAV metrics and exact-date aligned Nifty PR/TRI comparisons. Accept independently hand-checked TWR/XIRR/CAGR/risk examples, zero-denominator and missing-data unavailable tests, and proof that PR is never substituted for TRI.
5. **7B.5 — Complete multi-session simulation loop:** coordinate scheduled decisions, later-session opens, sourced actions, isolated accounting, daily NAV and analytics chronologically. Accept multiple deterministic cycles, strict event ordering, no future-data access, reconciled cash/holdings/NAV, explicit unavailable outcomes, and historical data blocked without explicit use-right and source-hash inputs.
6. **7B.6 — Reproducibility, independent audit and final readiness:** persist immutable run artifacts; independently verify hashes, event order, ledger economics, actions, fills, compliance, benchmark alignment and metrics; inspect actual raw/processed manifests, 504+ eligible TRI-aligned sessions, rights evidence, action coverage, ITC child prices and assumptions. Accept byte-stable runs, tamper detection, explicit READY/READY_WITH_RESTRICTIONS/BLOCKED outcomes, no Phase 5 mutation, and a runner that blocks ineligible real-data runs. A VALID audit is not a licensing or action-completeness certification.

## Major blockers before a defensible run

- Supplied NSE/Nifty files have no workspace agreement proving intended-use rights; confirm source terms before running or distributing results.
- Full dividend and split history is absent, and ITC Hotels price history is missing for the ITC demerger.
- EOD publication time is inferred; validate it. Daily open is only a coarse execution proxy.
- The 11 symbols are a fixed selected universe, not market-wide or historical index constituents.
- Statutory Indian trading charges and realistic liquidity/market-impact assumptions are unverified.

**Phase boundaries:** Phase 7B.6 completes reproducibility, independent audit and readiness only. It does not start Phase 8, Phase 9, Phase 10, or a new historical-performance run. The currently supplied data remain BLOCKED for an actual performance run; synthetic fixtures are audit/test inputs only.
