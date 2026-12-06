# Yubi Engineering Campus Challenge — Problem Statement 5

**Candidate:** Debeshi Sen  
**Institution / roll number:** Vellore Institute Of Technology | 23BDS1055

**GitHub repository:** https://github.com/debeshisen/yubi_ps_5_Atlas/  
**Final commit SHA:** [FINAL COMMIT SHA — complete at final release]

## 1. Problem Definition

Problem Statement 5 concerns an autonomous portfolio management system that can analyze investor needs, propose portfolio actions, manage risk and demonstrate safe, auditable operation. ATLAS addresses this as a deterministic research prototype for Indian-market portfolios. It does not provide investment advice or connect to a broker.

## 2. Solution Approach with Use Case

For a client mandate and versioned portfolio snapshot, ATLAS produces an explained proposal using six rule-based stages: Client Profiling, Market Intelligence, Allocation, Risk Monitoring, Rebalancing and Agent Orchestration. Consider a moderate-risk investor with a liquidity constraint: the agents summarize the mandate and available point-in-time data, propose target weights and orders, then pass the proposal to configured pre-trade compliance. Only approved orders reach the simulated execution service. Synthetic inputs remain labelled synthetic.

## 3. User Interface Design

The read-only Streamlit/Plotly dashboard has nine pages: Executive Overview, Client Portfolios, Agent Activity, Compliance Centre, Execution Monitor, Risk Analytics, Backtesting, Audit Centre and Market Data & Readiness. It reads persisted demo records and audited run artifacts; searchable, filterable, sortable and paginated tables accompany charts. It exposes no execution or repair action.

## 4. System Architecture and Technical Approach

Python 3.11 package, SQLite persistence, YAML configuration, PyYAML, Streamlit and Plotly. Agents consume provider-neutral point-in-time market data and return version-bound proposals. Compliance gates orders. Execution uses transactional state changes and simulated fills. Cash, fees and ledger accounting use integer paise. Historical backtesting composes the same agents, compliance and isolated accounting, uses later-session opens, and records provenance. A separate query-only auditor replays ledger/artifact data. Nine-page dashboard reads persisted outputs. Text flow: mandate/snapshot → as-of data → agents → compliance → simulated execution → ledger → audit/risk → dashboard.

## 5. Invariants, Concurrency and Edge Conditions

Version checks reject stale proposals. Per-client serialization and SQLite transactions protect state; failed execution rolls back. Duplicate requests are idempotent. Agents cannot mutate holdings. Unknown availability and future observations are excluded. Invalid or unavailable prices fail closed; missing sessions are not forward-filled. Auditor findings are diagnostic and never repair records. Synthetic metrics are not presented as historical performance.

## 6. Empirical Benchmarks and Performance Metrics

The recorded suite has 262 passing tests and zero failures. Dashboard artifacts contain 50 client accounts, two audited synthetic runs of 55 sessions each, 66 compliance decisions, 186 fills, and 50 VALID portfolio audits; the two run audits are also VALID. `atlas --agents-demo` completed in approximately 0.70 seconds in the recorded environment. This is a single seeded demonstration, not a complete challenge benchmark. Full challenge runtime, memory, and a 504-session historical run are NOT MEASURED/NOT VERIFIED. Supplied data show 744 common point-in-time equity/TRI sessions, but rights and total-return blockers prevent a historical performance claim.

## 7. Trade-Off Analysis and Scalability Limits

Deterministic rules and local SQLite make behavior inspectable and inexpensive, at the cost of simplified allocation, execution and liquidity models. Historical data cover only 11 selected equities; this is not market-wide evidence. Incomplete corporate actions, missing ITC Hotels prices, unverified source-use rights and an inferred availability convention block complete historical returns. Stress scenarios are controlled synthetic fixtures, not calibrated forecasts.

## 8. Mandatory AI Assistance Audit Log

ChatGPT and Codex were used for design discussion, code implementation, test authoring and documentation. Human review and phase approvals directed scope; generated changes were checked against project tests. A genuine issue arose in the AI-assisted XIRR implementation: endpoint/out-of-period cash flows could affect the measurement and the post-flow opening valuation could be counted twice. Review identified the timing/sign errors; XIRR was corrected to use negative opening value, strict-interior investor flows and positive terminal value, with endpoint flows excluded. Regression tests cover opening/intermediate/terminal timing, future flows, deposits/withdrawals and independently calculated return examples. The correction is documented in `docs/RISK.md` and `TEST_REPORT.md`.
