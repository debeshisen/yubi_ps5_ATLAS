# ATLAS Phase 8 — Stress Test Report

## Scope and labeling

All new stress data are controlled, synthetic fixtures. No raw or processed market CSV was edited, and no historical performance run or market-performance claim was produced. Tests exercise ATLAS's actual immutable `OHLCBar` contract/provider, historical runner, isolated integer-paise ledger, `HistoricalExecutionAdapter`, Phase 5 `ExecutionService`, compliance service, artifact store and independent auditors.

## Reusable scenario framework

`src/atlas/stress/scenarios.py` provides a versioned YAML loader, immutable `StressScenario`, deterministic `apply_scenarios()`, integer-paise shock rounding, scenario seed/ID provenance, sector and instrument targeting, and explicit `BarFault` records. Config is in `config/stress_scenarios/market_stress.yaml`.

Implemented configurations cover a crash/recovery, overnight gap and wider intraday range, repeated prolonged decline, zero-volume session, missing and stale marks, and a trading halt that removes the eligible bar. The API also supports targeted sector declines and inconsistent-bar faults. Invalid data conditions are returned as faults (or marked stale) rather than being constructed as a valid OHLC bar. Missing and halted bars stay missing; there is no forward filling.

Scenario application requires synthetic `OHLCBar` input, is stable by scenario ID, preserves the synthetic classification and raw source hash, and records IDs/seeds in provenance. Shocks use `Decimal` factors and integer paise. Seeds currently define reproducible direction for a volatility gap; no pseudo-random price path is generated.

## Results

Tests verify deterministic plan loading/transformation, shock arithmetic, positive and internally consistent OHLC, sector targeting, zero volume, stale/missing/halt faults, provenance, historical-data refusal, and that missing bars remain absent through the actual market-bar provider and historical runner.

Adversarial coverage also verifies actual `ExecutionService` rollback after injected failure, idempotent duplicate request replay, stale snapshot rejection without state changes, artifact tamper detection, and non-repair by the independent auditor. A newly exposed finding (session-count summary greater than pinned sessions) is rejected by `BacktestAuditor` as `SESSION_SUMMARY`.

The pre-Phase-8 full-suite baseline was **246 passed**. Phase 8 final test/compile/smoke results are recorded in `TEST_REPORT.md` after the completion verification.

## Limitations

Stress scenarios are deliberately small and deterministic, not a calibrated market model. “Sector” targeting uses caller-supplied instrument-to-sector labels. No scenario assigns probabilities, predicts recoveries, or models exchange-wide circuit rules, order-book depth, settlement, tax, or correlated multi-asset market dynamics. The 11-stock historical universe remains selected and cannot support market-wide generalisation. No real-market performance is implied.
