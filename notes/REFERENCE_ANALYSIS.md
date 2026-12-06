# Reference Analysis

Phase 0 review of the three supplied reference projects. Reference files were read only.

## Projects found

The workspace uses different folder names from the brief:

| Brief label | Workspace folder | Primary focus |
|---|---|---|
| Ganesh | `references/yubi-challenge-p5-portfolio-management-main/yubi-challenge-p5-portfolio-management-main/` | Deterministic controls and execution |
| WealthPilot | `references/wealthpilot-main/wealthpilot-main/` | Client-facing dashboard and monthly agents |
| Hemanth | `references/yubi-challenge-5-master/yubi-challenge-5-master/` | 504-session simulation |

## Comparison

| Area | Ganesh (primary) | WealthPilot | Hemanth |
|---|---|---|---|
| Shape | Layered `pm` package: domain, market, clients, compliance, agents, execution, audit, backtest | Compact `src` modules for profiling, allocation, risk, rebalancing, compliance and Streamlit | Compact `src` modules for models, market simulator, compliance, portfolio, agents and API |
| Portfolio / money | Integer paise and integer quantities; explicit portfolio and instrument models | Asset-class dollar balances and float weights | Share/price and cash floats |
| Compliance | Pure batch post-trade rules configured by versioned YAML; rule IDs and separate passive scanner | Central pre-trade gate with restrictions and audit decisions | Directional checks permit trades that do not worsen a pre-existing breach |
| Execution / ledger | Serialized per-client gate, broker simulator, lot checks, fees, append-only fills and replayable audit trail | Simulation applies approved trades; README explicitly notes zero transaction costs | Trades applied by portfolio manager after checks; no comparable cost-aware ledger evidenced in reviewed files |
| Agents | Allocator, rebalancer, risk monitor, cash flow, orchestrator; rogue agent for adversarial tests | Client profiler, allocation, risk, rebalancing and compliance agents | Agents/EventBus and portfolio manager; primarily orchestration around simulation |
| Market / evaluation | Seeded simulator and no-lookahead feed; benchmark, metrics and backtest modules | Synthetic monthly returns, two-year horizon, client analytics | Seeded GBM-style market simulator intended for 504 daily sessions |
| UI | CLI and report-oriented architecture | Streamlit + Plotly dashboard; client and audit views | FastAPI/static dashboard |
| Verification | Unit, invariant, property and adversarial suites; deterministic/no-lookahead/benchmark checks | README reports 25 tests, including restrictions, malformed inputs, reproducibility and stress | Compliance, portfolio, simulation and invariant test files; README reports end-to-end simulation |

## Useful ideas to carry forward

- **Ganesh:** integer paise and quantities; rules as versioned data; pure projected-state validation; a single serialized gate into execution; batch atomicity; explicit audit events; deterministic feeds; property and adversarial verification.
- **WealthPilot:** clear client profiling and separation of allocation, risk and rebalancing responsibilities; dashboard views organized around client outcomes and compliance; simple risk-aware fallback allocation.
- **Hemanth:** a daily 504-session simulation cadence and explicit pre/post trade compliance flow as a useful integration scenario.

## Limitations and ATLAS responses

1. Ganesh's reviewed compliance engine explicitly projects trades with zero fees, while its broker applies fees afterward. That can approve a portfolio that actual execution pushes across a boundary. ATLAS will project configured fees and slippage before approval, then validate actual fill state before committing it.
2. A gate lock alone is insufficient if callers can submit an old portfolio snapshot. ATLAS's execution service will own the authoritative state under a per-client lock and require a version/state reference on each proposal.
3. A simple threshold or asset-class allocator does not establish an investment edge. ATLAS will make proposals explainable and compare results against passive, equal-weight, and static risk-profile baselines.
4. WealthPilot is explicitly synthetic, monthly, and zero-cost; its useful dashboard and agent separation do not meet ATLAS's Indian-market, daily-costed simulation needs on their own.
5. Hemanth's README examples and model describe dollar/float quantities and a simplified generated market. Those are not reliable Indian market data or regulatory cost assumptions. ATLAS will label synthetic data, keep paise-based accounting, and treat rule/cost schedules as documented simulation configuration.
6. The current Phase 0 inspection was selective, based on READMEs, manifests, project instructions and representative source/tests. No claims are made about unreviewed files or benchmark outcomes.

## Dependencies and provenance

The primary reference pins Python 3.11 and NumPy, pandas, PyYAML and matplotlib, with pytest/Hypothesis development tools. WealthPilot's requirements include Streamlit and Plotly among a larger set; Hemanth uses NumPy, pandas and SciPy. ATLAS will keep a smaller dependency set and add dashboard/optimization libraries only when their phase requires them. These are architectural references; no repository was copied or modified.
