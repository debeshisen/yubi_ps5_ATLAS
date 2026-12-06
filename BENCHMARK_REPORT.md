# ATLAS Benchmark and Evidence Report

## Scope

This report distinguishes persisted synthetic demo artifacts from a full Yubi challenge run. No complete 504-session historical performance run has been verified. Synthetic demonstration metrics are not Indian-market performance.

## Verified artifact counts

| Measure | Recorded result | Basis |
|---|---:|---|
| Persisted demo clients | 50 | Dashboard verification |
| Persisted agent reports | 50 reports; six agent stages per report | Dashboard verification |
| Persisted synthetic backtest runs | 2 | Dashboard verification; both audits VALID |
| Sessions per synthetic run | 55 each | Persisted run artifacts |
| Compliance decisions | 66: 32 approvals, 34 rejections | Persisted dashboard records |
| Execution outcomes | 436 rejected outcomes; 186 fills | Persisted dashboard records |
| Partial fills | 0 observed | Dashboard verification; empty state shown |
| Portfolio audit reports | 50 VALID | Persisted audit reports |
| Run audit reports | 2 VALID | Persisted run audits |
| Execution ledger events | 302 | Persisted dashboard records |
| Market observations displayed | 8,195 equity and 1,490 Nifty PR/TRI observations | Processed local records; PR and TRI remain distinct |

These are counts of local demonstration artifacts, not challenge-run metrics. The 50 accounts, 50 agent reports and two 55-session runs do not constitute one 50-client/504-session evaluation.

## Runtime and environment

- Full challenge run runtime: **NOT MEASURED**.
- Existing `py -3.11 -m atlas.cli --agents-demo` smoke/demo command: **0.70 seconds** in one measured run; it is not a full challenge run.
- Full test suite: **262 passed, 0 failed** in **21.48 seconds** in the post-organization rerun; the earlier Phase 9 run recorded 37.04 seconds.
- Memory usage and throughput: **NOT MEASURED**.
- Environment: Windows PowerShell, Python 3.11.4. CPU model, RAM, GPU and storage: **NOT MEASURED**.

## Historical coverage and compliance evidence

The supplied selected-equity data have **744** common point-in-time eligible sessions with Nifty TRI, covering 05-Dec-2023 through 03-Dec-2026; each Nifty PR/TRI file has 745 observations. The 11-stock universe is narrow. Data-use rights and completeness of corporate actions are unresolved, ITC Hotels marks are absent, and the NSE availability convention is inferred. These facts block a complete historical total-return evaluation.

- Challenge-level zero-compliance-breach result: **NOT VERIFIED**.
- Challenge-level zero-unsuitable-trade result: **NOT VERIFIED**.
- Full 504-session backtest outcome: **NOT VERIFIED**.
- Audit integrity of persisted demo artifacts: **50 portfolio reports VALID; two synthetic run reports VALID**. This confirms internal checks, not data licensing or external source truth.

Source records: `docs/DASHBOARD_VERIFICATION.md`, `TEST_REPORT.md`, `PROGRESS.md`, `notes/PHASE7_DATA_REPORT.md` and `notes/DATASET_MANIFEST.md`.
