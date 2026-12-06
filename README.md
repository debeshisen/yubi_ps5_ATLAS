# ATLAS — Autonomous Portfolio Management System

ATLAS is a research prototype for **Yubi Engineering Campus Challenge, Problem Statement 5: Portfolio Management**. It demonstrates a proposal-led portfolio workflow for Indian-market instruments, deterministic compliance checks, simulated execution, integer-paise accounting, independent audit, risk analysis, stress testing, historical-data readiness checks, and a read-only dashboard.

ATLAS is not an investment adviser or brokerage. It has no live order-routing integration. Synthetic demonstrations are labelled as synthetic; they are not Indian-market performance.

### Executive Overview

![ATLAS Executive Overview](Exec.png)

### Client Portfolios

ATLAS provides individual client-level portfolio views, including holdings, allocation and account details.

![Client Portfolio Overview](Client1.png)

![Client Portfolio Details](Client2.png)

## What it does

- **Six agent stages:** Client Profiling summarizes objectives and constraints; Market Intelligence reports as-of returns, volatility, regimes and data limits; Allocation proposes constrained target weights; Risk Monitoring reports available risk and concentration observations; Rebalancing derives threshold-based orders; Agent Orchestrator coordinates the workflow and records explanations and provenance. Agents are proposal-only.
- **Compliance and execution:** A deterministic configured ComplianceEngine validates proposals. The Phase 5 ExecutionService serializes updates per client, binds orders to portfolio versions, uses SQLite transactions and a simulated broker, and rolls back failed executions.
- **Accounting and audit:** Cash and costs use integer paise. The event ledger is hash-linked. A separate read-only auditor replays raw persisted events and reports VALID, INVALID or INCONCLUSIVE without repairing data.
- **Risk, backtesting and stress:** Statistical metrics expose availability and assumptions. The historical runner enforces point-in-time inputs and later-session execution, but historical performance is currently blocked by data rights and corporate-action/valuation gaps. Deterministic stress scenarios test actual ATLAS components using synthetic fixtures.
- **Dashboard:** Nine read-only Streamlit pages: Executive Overview, Client Portfolios, Agent Activity, Compliance Centre, Execution Monitor, Risk Analytics, Backtesting, Audit Centre, and Market Data & Readiness. Tables support search, filtering, sorting, pagination and CSV export.

## Architecture and execution flow

Textual flow: **mandate + run-scoped snapshot → point-in-time observations → six-stage agent orchestration → version-bound proposal → pre-trade compliance → simulated or historical adapter → integer-paise ledger → post-fill validation → independent audit and risk outputs → read-only dashboard**.

`src/atlas/` contains the package. Main boundaries are `agents/`, `market_data/`, `compliance/`, `execution/`, `backtest/`, `risk/`, `audit/`, `stress/`, and `dashboard/`. Configured compliance limits, risk thresholds, settings and stress scenarios are in `config/`. Architecture and phase records are in `docs/`.

## Technology

Python 3.11, SQLite, PyYAML, Streamlit and Plotly. Pytest is used for tests. The application uses deterministic rule-based agents; no LLM or paid service is required at runtime. `requirements.lock` pins the Windows/Python 3.11 dependency set used for this submission. No Docker image is required.

## Install and run

From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
```

The one-command sample evaluation is the existing seeded synthetic agent/execution/audit demonstration:

```powershell
$env:PYTHONPATH='src'; py -3.11 -m atlas.cli --agents-demo
```

It runs the proposal through configured compliance and local simulated execution, then audits the temporary ledger. It is a smoke/demo command, **not** the 50-client, 504-session challenge run. The measured command time in this environment was about 0.70 seconds; full challenge runtime is not measured.

To prepare and launch the populated local dashboard:

```powershell
$env:PYTHONPATH='src'; py -3.11 -m atlas.dashboard.seed_demo
$env:PYTHONPATH='src'; streamlit run src/atlas/dashboard/app.py --server.address 127.0.0.1 --server.port 8501
```

Open `http://localhost:8501`. Demo data is persisted under `data/dashboard_demo/`; seeding refuses to overwrite an existing directory. The dashboard does not execute trades, import data or run a backtest. Details and page-by-page verification: [Dashboard guide](docs/DASHBOARD.md) and [verification report](docs/DASHBOARD_VERIFICATION.md).

## Tests and CLI

```powershell
python -m pytest -q
python -m compileall -q src tests
```

Other maintained demonstrations include `py -3.11 -m atlas.cli`, plus `--execution-demo`, `--risk-demo`, `--audit-demo`, `--audit-demo --all-clients`, and `--corrupt-ledger-demo`. Historical import/validation commands are listed by `py -3.11 -m atlas.cli --help`; they require owner-supplied data and explicit licensing notes. `pyproject.toml` also declares the `atlas` console entry point for package installation.

## Reproducibility and verified evidence

Seeds and configuration are explicit. PIT data queries exclude unknown or future availability; synthetic and historical provenance remain distinct. The recorded Phase 9 suite result is **262 passed, 0 failed**; compilation passed. The persisted dashboard demonstration contains 50 client accounts, 50 agent reports, 66 compliance decisions (32 approvals and 34 rejections), 186 simulated fills, 50 VALID portfolio audits and two VALID **synthetic** run audits. Two persisted synthetic runs each contain 55 sessions. See [BENCHMARK_REPORT.md](BENCHMARK_REPORT.md), [TEST_REPORT.md](TEST_REPORT.md), and [PROGRESS.md](PROGRESS.md). These figures are demo artifact counts, not challenge-level outcome claims.

## Limitations

The historical sample is limited to 11 selected equities and cannot support market-wide generalisation. Supplied files have 744 common point-in-time equity/TRI sessions, but a complete, rights-cleared 504-session performance run is **not verified**. Source reuse rights, complete dividend/split coverage, ITC Hotels post-demerger prices, and the inferred NSE end-of-day availability time remain blockers. Costs and liquidity are illustrative. Hardware, memory use, full challenge runtime, zero-breach evidence and zero-unsuitable-trade evidence are not measured or verified. See [risk limits](docs/RISK.md) and the [final checklist](FINAL_SUBMISSION_CHECKLIST.md).
