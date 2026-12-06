# ATLAS Decisions

## Phase 9

62. **Keep dashboard pages read-only.** Dashboard code consumes persisted Phase 5 account snapshots and Phase 7B run artifacts; it does not call agents for new recommendations or invoke compliance/execution/backtest mutation paths.
63. **Open account SQLite only in query-only mode.** Configure with `ATLAS_DB_PATH`; missing account storage is an explicit empty state, not a reason to create a database.
64. **Require artifact hash verification and independent audit before showing performance values.** INVALID/INCONCLUSIVE run curves/metric values are hidden; audit status/findings remain visible. Source hashes, audit validity and data-use rights remain distinct claims.
65. **Never estimate current AUM without current position marks.** Persisted cash is shown separately; quantities without point-in-time marks do not become portfolio values or allocation weights.
66. **Keep Nifty TRI and PR as separate persisted series.** The dashboard identifies each from recorded benchmark IDs and never aliases PR into TRI.
67. **Keep historical-readiness blockers prominent.** Unverified usage rights, run pins, incomplete action coverage, ITC Hotels prices, inferred availability, illustrative costs/liquidity and the selected 11-stock limitation are visible in the UI.

## Phase 8

57. **Keep stress data synthetic, explicit and separate from historical bars.** Stress transforms require `ObservationKind.SYNTHETIC`; outputs preserve source hashes and include scenario ID/seed lineage. Data-quality faults remain explicit or unavailable rather than repaired or forward-filled.
58. **Use integer-paise stress price math with Decimal rounding.** Scenario transformations create positive integer OHLC values; no floating-point values become prices or accounting values.
59. **Exercise real service boundaries in adversarial tests.** Phase 5 failure/idempotency/version checks use temporary SQLite repositories; Phase 7 checks use actual provider, runner, isolated ledger and auditor. Tests do not substitute a whole-system mock.
60. **Treat persisted run summaries as audit inputs.** Independent audit checks evaluated sessions against both the persisted manifest and pinned run calendar. SHA-256 remains tamper evidence only when expected digests are protected independently.
61. **Do not infer operational security from local simulator tests.** The in-process broker has no network routing path. Deployment hardening, privileged host attacks, market microstructure and production exchange behavior remain outside this prototype.

## Phase 0

1. **Build a modular monolith.** The references demonstrate that domain, compliance, agents, execution, audit and backtesting can be cleanly separated without distributed services. This keeps the prototype reproducible and inspectable.
2. **Use integer paise for all cash and transaction amounts.** Floating-point portfolio accounting makes exact reconciliation and boundary decisions fragile. Statistical calculations may use floating point after extracting validated series.
3. **Treat compliance as independent, deterministic authority.** Agents may recommend but cannot mutate holdings or write ledger events.
4. **Include estimated costs in pre-trade projected state; validate actual fills again.** The primary reference's reviewed engine projects trades with zero fee while its broker charges fees, leaving a boundary gap. ATLAS closes it at both projection and commit.
5. **Bind proposals to a portfolio version and serialize per client.** This prevents two valid proposals against one old snapshot from being approved sequentially as if no first trade occurred.
6. **Make rules and cost schedules versioned configuration.** Default limits and rates are prototype assumptions; configuration must not be presented as regulatory advice or current statutory truth.
7. **Preserve data provenance and point-in-time access.** Synthetic and historical data must remain identifiable, and agents cannot see future observations.
8. **Keep the initial implementation dependency-light.** Add Streamlit/Plotly in the dashboard phase and optimization packages only if a simpler deterministic method proves inadequate.

## Open decisions for implementation

- Which market-data sources can be used with suitable access terms and licence conditions.
- Exact educational transaction-cost schedule and effective-date representation; verify rates from authoritative primary sources before encoding any statutory component.
- Storage format for run artifacts and whether the ledger remains in-memory for the prototype or uses a durable local format.

## Phase 4

9. **Keep compliance pure and stateless.** It evaluates a complete proposal against a supplied snapshot and caller-supplied turnover history. Phase 5's serialized execution gate will own reservations and persistence; the deterministic rule engine remains independently testable.
10. **Define rolling turnover as gross two-sided notional / initial invested capital.** Count each buy and sell notional over current plus prior 251 trading sessions. The configured client limit is applied to the sum of prior executed/reserved events and the complete proposed batch.
11. **Use directional breach remediation for portfolio metrics only.** Max/min breach severity may not worsen; structural failures, shorting, negative cash, stale data and turnover excess remain hard rejects.
12. **Keep all transaction-cost assumptions explicitly educational.** The default 10 bps transaction cost and 5 bps slippage are configurable examples and make no assertion about statutory Indian rates.
13. **Use synthetic instrument metadata to make the sample allocation universe feasible.** Add multiple equity definitions while preserving sovereign issuer/sector identity across synthetic G-sec/T-bill definitions; synthetic labels are not market listings or historical observations.

## Phase 5

14. **Use SQLite as the local authoritative portfolio store.** SQLite transactions, WAL, foreign keys, durable synchronous writes and `BEGIN IMMEDIATE` provide a dependency-free persistence boundary for this prototype; per-client service locks and optimistic snapshot versions make stale proposals explicit.
15. **Commit actual fills and state atomically.** Compliance evaluates an estimate before the broker simulator is called; actual fill prices, costs, cash and positions are then independently checked. The complete committed fill set, turnover events, snapshot version and proposal result share one database transaction.
16. **Reserve turnover while each proposal is processed.** The reservation is part of the same exclusive transaction, so another request cannot approve against the same client allowance. It is replaced by actual filled notional or released on rejection/failure; aged records expire from the rolling window.
17. **Keep an append-only SHA-256 hash-linked event ledger and replay economic state from it.** Hash integrity is verifiable but not tamper-proof against an administrator able to rewrite the entire database and chain; Phase 6 independent audit should compare replay against snapshots and invariants.
18. **Use deterministic simulator fills, not external brokerage integration.** Synthetic fills and educational fees/slippage make the state lifecycle testable without presenting simulated performance as market performance or sending real orders.

## Phase 6

19. **Keep statistical risk and accounting state separate.** Risk metrics may use floating-point statistical calculations over validated returns, but account balances and any execution decisions remain integer-paise values owned by Phase 5.
20. **Do not infer real Indian performance from synthetic observations.** Synthetic marks can support clearly labelled scenario exposure; synthetic-only return, volatility, drawdown, VaR, Sharpe and benchmark performance remain unavailable.
21. **Use current holdings as fixed weights for historical descriptive risk.** Without historical position snapshots, a true historic portfolio return series cannot be reconstructed. Reports disclose this constant-current-weight approximation; historical backtesting remains Phase 7.
22. **Use end-of-period flow adjustment for time-weighted returns and bounded bisection for XIRR.** Valuations are post-flow; dated positive deposits and negative withdrawals are explicit. Missing flow-time valuation, nonpositive capital, unbracketed XIRR or insufficient points yields unavailable rather than a guess.
23. **Treat the SQLite ledger as audit input, not as trusted reconstruction code.** The Phase 6 auditor independently reads and hashes raw events, rebuilds economic balances, reconciles snapshots, and is query-only. It reports inconclusive when mandatory supporting instrument data are absent and never auto-repairs.
24. **Make risk thresholds illustrative, versioned YAML and alert cooldown local to a monitor.** No risk alert is allowed to initiate an order; durable alert history and cross-process deduplication are outside Phase 6.

## Phase 7B.1

25. **Keep OHLC bars alongside the established scalar market-data interface.** `MarketBarProvider` is separate and read-only; validated closes adapt to `MarketObservation` so existing agents and earlier providers need no interface change.
26. **Require both timestamps and explicit sessions for bar eligibility.** An `as_of` query withholds bars whose observation or known availability is later, and withholds unknown availability. Session membership comes only from a caller-supplied calendar; no weekdays, filling or inferred sessions are allowed.
27. **Pin the NSE EOD availability convention as an assumption.** `nse-eod-next-session-0915-ist-v1` represents an inferred next-session 09:15 IST availability time, not a source-confirmed publication fact. Configs retain this version.
28. **Add only inert backtest records in 7B.1.** Config, run and result contracts capture reproducibility inputs, but `NOT_RUN` remains the default and no engine or performance calculation is introduced.

## Phase 7B.2

29. **Keep historical account state in a run-scoped ledger.** Funding, trades, external cash flows, corporate actions and valuations are immutable hash-linked events. The ledger does not call or mutate Phase 5 repository state; invalid event appends fail without partial state change.
30. **Calculate NAV only from cash, integer-quantity holdings at eligible same-session unadjusted closes, and recognized receivables.** Missing, future, unknown-availability or adjusted marks produce a recorded `UNAVAILABLE` valuation. Raw prices plus action-ledger movements are the supported accounting convention; adjusted prices are not combined with actions.
31. **Represent dividends as two events.** Record-date holdings create an integer-paise receivable; a separate sourced payment-date event transfers it into cash. Missed entitlement/payment sessions fail closed.
32. **Apply sourced corporate actions once by a stable event fingerprint.** Bonus/split/demerger ratios must yield exact integer shares; fractional cash-in-lieu is unavailable without sourced terms. Every action event retains URL, note, ID and availability timestamp.
33. **Treat incomplete action coverage as ineligible for a complete total-return result.** A price-only outcome is explicitly `UNAVAILABLE` for total-return accounting. ITC holdings across the known demerger are blocked when child prices or structured entitlement terms are missing; no child value is guessed.

## Phase 7B.3

34. **Keep the decision engine and execution-open source separate.** Agents receive only `MarketObservation` values adapted from bars eligible at their explicit `as_of`. The execution adapter is not a dependency of the agent engine and returns only open price plus lineage after order freeze; it never returns execution-session high, low, close or volume.
35. **Require the first supplied instrument session strictly after the decision's local date.** Same-session execution is prohibited. Missing session/open or unknown availability is `UNAVAILABLE`; no later price is carried forward and the order is not silently delayed.
36. **Freeze deterministic, snapshot-versioned orders before fill access.** IDs derive from client, version, timestamp and order terms. Liquidity capacity is fixed from eligible earlier-session volumes and a configured participation fraction; the fill-session volume is never used.
37. **Reuse both existing authorities for fills.** Pre-trade decisions use `ComplianceEngine.evaluate`; tentative fills reuse `BrokerSimulator` cost/slippage math and are validated against actual post-fill state/prices with `validate_post_trade`. Only a passing tentative batch is appended to the isolated 7B.2 ledger.
38. **Treat daily-bar open fills as a proxy.** The raw EOD bar can become available after the open; it is accessed only after order freeze for historical replay and does not establish a live achievable fill or tick-level availability.

## Phase 7B.4

39. **Calculate investment returns from realized run-ledger NAVs.** Performance analytics consumes `NAVResult` values and external `CASH_FLOW` events; current-weight Phase 6 portfolio-return estimates are not used as historical holdings reconstruction.
40. **Require consecutive explicit exchange sessions for daily statistics.** Missing, unavailable, invalid or non-positive NAV, or an external flow without a same-session post-flow NAV, makes the return path unavailable. No interpolation, carry-forward or synthetic substitute is allowed.
41. **Use post-flow endpoint conventions for TWR and XIRR.** Deposits are positive account movements and withdrawals negative in ledger events. For TWR, subtract deposits (or add back withdrawals) from post-flow NAV. XIRR delegates to Phase 6: opening NAV negative, strict-interior deposits negative, withdrawals positive, terminal NAV positive; endpoint flows are omitted.
42. **Make statistical assumptions mandatory and explicit.** Annual risk-free return, annual MAR, sessions/year and VaR confidence are required configuration. Annualization assumptions are not hidden.
43. **Keep Nifty 50 TRI and PR independent.** TRI is the primary total-return benchmark; PR is a separate price-return diagnostic. Each requires point-in-time data and exact shared return dates. Missing TRI cannot be repaired with PR.
44. **Restrict total-return claims when event coverage is incomplete.** Analytics defaults corporate-action eligibility to unavailable; `BLOCKED`/`UNAVAILABLE` restricts return and TRI-comparison claims. PR diagnostics remain separate.
45. **Report each metric with its computation record.** Results include status/reason, method, explicit configuration, count, date range, benchmark reference, excluded sessions and price/source/hash provenance. Floating point is statistical only; NAV, costs and turnover remain integer paise.

## Phase 7B.5

46. **Run historical cycles in chronological session order.** The runner applies known actions and flows, then executes only orders frozen by an earlier decision on the first later eligible session. It marks a prior session close only at a later cut where that close is actually available, and makes the post-close decision after that mark. It does not call the one-cycle helper in a way that would move fills ahead of later intervening events.
47. **Apply sourced effective-session actions before that session's open fills.** This preserves entitlements for holders at the applicable record/effective date. An action that becomes available too late to reconstruct entitlement safely blocks the run instead of retroactively changing a prior decision or silently changing holdings.
48. **Do not postpone an unavailable execution.** Missing opens, unknown availability, missing eligible sessions and unresolved snapshot versions produce explicit outcomes. Pending orders at the end of the run are marked unavailable; a bounded/interrupted run is `INCOMPLETE` and does not claim final metrics.
49. **Gate historical data before market use.** Historical or mixed bars require explicit data-use confirmation and source hashes. Synthetic inputs remain labeled as fixture data and cannot support actual Indian-market performance claims. Action coverage is an independent gate for total-return accounting.
50. **Persist a stable canonical run artifact.** Artifact serialization uses stable field/key ordering and includes the run configuration, source hashes, decisions, compliance, execution outcomes, hash-linked ledger events and analytics. Independent replay/audit remains Phase 7B.6; this artifact format is not a substitute for that audit.
51. **Use the consolidated Phase 7B roadmap.** 7B.5 is the chronological loop; 7B.6 combines reproducibility, independent audit and final data readiness. Phase 8 is adversarial/stress testing, followed by the Phase 9 Streamlit/Plotly dashboard and Phase 10 final integration/competition demonstration.

## Phase 7B.6

52. **Persist immutable run artifacts by run ID.** Write deterministic canonical JSON and a detached digest using staged, atomic directory publication. A duplicate run ID fails instead of overwriting evidence. Filesystem modification times are operational metadata and are excluded from the result digest.
53. **Audit serialized events independently.** The auditor reads persisted JSON and recomputes the event chain and account state itself; it does not use `BacktestLedger.replay()` or runner summary hashes as proof. It checks cash, integer holdings, receivables, corporate-action terms, costs, NAV, point-in-time decisions, later-session fills, compliance, benchmark dates and reported metrics. It never repairs the artifact.
54. **Separate consistency from eligibility.** `VALID` means internal artifact/event/metric checks passed and does not imply licensing permission, source truth or complete corporate-action coverage. Missing source files make the audit inconclusive; mismatches make it invalid.
55. **Fail closed on readiness.** Real historical/mixed runs require the centralized readiness assessment, explicit use-right review evidence and pinned hashes. Incomplete actions block total-return runs; missing ITC Hotels marks block ITC across the demerger. Restricted scope and educational costs remain visible restrictions.
56. **Stop the 7B sequence at 7B.6.** Readiness is consolidated into this subphase. Phase 8 requires separate approval.
