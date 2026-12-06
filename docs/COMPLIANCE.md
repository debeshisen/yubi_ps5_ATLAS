# ATLAS Compliance Engine — Phase 4

This is a deterministic educational simulation control. Configured values are **illustrative only** and are not Indian statutory limits, investment advice, or a guarantee of regulatory compliance.

## Interfaces and decision structure

`ComplianceEngine.evaluate(mandate, snapshot, proposal, instruments, observations, trading_session, turnover_history)` validates the complete proposal batch and returns an immutable `ComplianceDecision` containing allow/reject, client ID, evaluated snapshot version, ruleset version, decision timestamp, estimated post-cost `ProjectedPortfolio`, structured `RuleResult` values, and all rejection reasons. It has no broker, execution, ledger, mutation, or agent dependency.

`validate_post_trade(...)` accepts a supplied actual `PortfolioSnapshot` and independently recalculates mandatory checks using actual cash/positions and current valid marks. It does not trust the projected estimate. A failed result must not be treated as a compliant state.

## Rules and default illustrative settings

| Rule ID | Check | Default / source |
|---|---|---|
| `SNAPSHOT-01..04` | Client identity, expected version, timezone-aware decision time, snapshot not from the future | Structural requirements |
| `DATA-01..10` | Known instrument, unique observation, no future observation/publication, age limit, valid/missing flags, INR integer-paise unit, available mark for order and every current holding | `max_price_age_seconds: 604800` (7 days); publication time required |
| `ORDER-01..05` | Non-empty batch, no duplicate instrument orders, positive integer quantity, valid BUY/SELL side, lot multiple | One consolidated order per instrument in a batch |
| `MANDATE-01..02` | Restricted and permitted instruments | Buy restricted/not-permitted instruments rejected. Sells to reduce existing restricted holdings may be corrective |
| `SHORT-01..02` | No sale beyond held units; no negative projected/actual holdings | Shorting disabled by default |
| `CASH-01` | Projected cash cannot be negative | Includes costs and slippage |
| `CASH-02` | Cash balance remains above mandate minimum liquidity in paise | Compared in absolute integer paise |
| `EXPOSURE-EQUITY` | Equity and equity mutual-fund weight <= client ceiling | Client mandate |
| `EXPOSURE-FIXED-INCOME` | Government securities and T-bills >= client floor | Client mandate |
| `CONCENTRATION-INSTRUMENT` | Maximum individual holding weight | Client mandate |
| `CONCENTRATION-ISSUER:*` | Aggregate issuer weight | 50% prototype default |
| `CONCENTRATION-SECTOR:*` | Aggregate sector weight | 65% prototype default |
| `POSITION-01:*` | Maximum units per instrument | 100,000,000 units prototype default |
| `LIQUIDITY-01` | Orders/actual holdings must use an allowed liquidity class when metadata exists | `liquid`, `moderate` allowed |
| `TURNOVER-01` | Valid current trading-session index and no future turnover events | Caller supplies integer session indices |
| `TURNOVER-02` | Rolling gross turnover within the client's cap | 252 trading sessions; denominator is initial investment paise |

The exact ruleset and educational cost model are in `config/compliance_rules.yaml`. Issuer and sector concentration use total portfolio market value, including cash, as denominator. Equity and fixed-income exposures also use total portfolio value including cash. Instrument concentration uses each position divided by total portfolio value.

## Costs and projected portfolio

For each BUY or SELL, gross notional is `integer quantity * integer paise price`. The configured cost model estimates transaction charges at 10 basis points and slippage at 5 basis points, each rounded half-up to paise. These are generic educational assumptions, not a claim about current or historical NSE/SEBI/STT/GST/stamp/DP rates. Minimum cost defaults to zero. BUY cash decreases by notional + estimated costs + slippage; SELL proceeds increase cash by notional less those amounts. Holdings are marked at the unadjusted observed price. The complete batch is projected before any portfolio-level checks.

## Turnover calculation

Gross turnover counts **both buys and sells at market notional**; costs and slippage are excluded from turnover notional. For session index `t`, include events with `t - 252 < event_session <= t`, i.e. the current session and prior 251 sessions. Rolling ratio is `(prior executed/reserved gross notional + gross notional of this complete proposal batch) / initial_investment_paise`. It must be <= the client `maximum_turnover`. This is a configured prototype definition, not an industry/regulatory turnover formula.

The compliance engine is pure and does not retain history. The caller supplies `TurnoverEvent` values for executed trades and any proposals reserved earlier in the same serialized decision window. Phase 5's execution service atomically reserves and updates those events in the per-client execution gate so separate proposals cannot each reuse the same turnover headroom. All distinct orders within one proposal batch are aggregated before evaluation.

## Existing breaches and remediation

For portfolio-level max/min constraints, compute violation severity before and after the projected batch. An existing breach is allowed to persist or improve; a batch is rejected if it worsens that breach. The decision marks improvements with `RuleResult.remediated`. Structural failures (invalid order, stale price, restricted purchase, shorting, negative cash, turnover excess) remain mandatory and cannot be excused by directional remediation. Selling a restricted holding is permitted as a potential corrective action; post-trade rules still apply.

## Batch policy and state safety

One proposal is one all-or-none decision. Every order is validated together and the resulting state is checked together. If any mandatory check rejects, `allowed` is false and callers must submit none of the batch. The returned projected state on a portfolio-rule rejection is diagnostic only; it is never committed. The input mandate, snapshot, instruments and observations are not modified. This phase does not implement an execution gate, ledger, or persistence boundary.

