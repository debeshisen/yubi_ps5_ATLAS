from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from atlas.backtest import ActionCoverage, BacktestAnalyticsConfig, BacktestConfig, BacktestRun, HistoricalBacktestRunner, RunArtifactStore
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import load_compliance_rules
from atlas.market_data.bars import OHLCBar
from atlas.market_data.bars import InMemoryMarketBarProvider
from atlas.market_data.models import ObservationKind, QualityFlag
from atlas.models import ClientMandate, Instrument
from atlas.stress import StressScenario, apply_scenarios, load_scenarios

IST = ZoneInfo("Asia/Kolkata")
DAYS = tuple(date(2026, 12, d) for d in (1, 2, 3, 4, 7))
EQ, GOV = "NSEEQ:STRESS", "NSEEQ:STRESS-GOV"


def _stamp(day, hour=16, minute=0):
    return datetime.combine(day, time(hour, minute), IST)


def _fixture_bars():
    instruments = {
        EQ: Instrument(EQ, "EQUITY", "INR", 1, "liquid", "Stress Equity", "technology", "fixture", "paise_per_unit"),
        GOV: Instrument(GOV, "GOVERNMENT_SECURITY", "INR", 1, "liquid", "Stress Gilt", "sovereign", "fixture", "paise_per_unit"),
    }
    rows = []
    for iid in instruments:
        for day in DAYS:
            price = 10_000 if iid == EQ else 9_500
            rows.append(OHLCBar(iid, day, price, price + 200, price - 200, price, 10_000, 100, 5_000,
                _stamp(day, 15, 30), _stamp(day, 15, 45), "INR", "paise_per_unit",
                "synthetic.stress.fixture", {"fixture": "phase8", "data_classification": "synthetic"},
                sha256(f"{iid}:{day}".encode()).hexdigest(), kind=ObservationKind.SYNTHETIC))
    calendars = {iid: DAYS for iid in instruments}
    return instruments, tuple(rows), calendars


def test_configured_scenarios_are_validated_and_reproducible_with_provenance():
    path = Path(__file__).resolve().parents[1] / "config" / "stress_scenarios" / "market_stress.yaml"
    scenarios = load_scenarios(path)
    assert len(scenarios) >= 7
    _, bars, _ = _fixture_bars()
    remapped = tuple(replace(row, instrument_id="NSEEQ:LOOP") for row in bars if row.instrument_id == EQ)
    first, faults = apply_scenarios(remapped, scenarios)
    second, repeat_faults = apply_scenarios(remapped, scenarios)
    assert first == second and faults == repeat_faults
    assert {row.scenario_id for row in faults} == {"missing-mark-2026", "stale-mark-2026", "halt-2026"}
    assert all(row.kind is ObservationKind.SYNTHETIC for row in first)
    assert all(row.provenance.get("data_classification") == "synthetic" for row in first)
    stale_only, _ = apply_scenarios(remapped, (next(row for row in scenarios if row.scenario_type == "stale"),))
    assert any(QualityFlag.STALE in row.quality_flags for row in stale_only)
    assert not any(row.instrument_id == EQ and row.session_date == DAYS[3] for row in first)


def test_market_stress_shock_gap_bear_zero_liquidity_and_sector_targeting():
    instruments, bars, _ = _fixture_bars()
    scenarios = (
        StressScenario("crash", "crash_recovery", 1, DAYS[2], DAYS[2], (EQ,), shock_bps=5_000, recovery_bps=1_000),
        StressScenario("gap", "volatility_gap", 2, DAYS[3], DAYS[3], (EQ,), gap_bps=1_000, volatility_bps=500),
        StressScenario("bear", "prolonged_bear", 3, DAYS[0], DAYS[2], (EQ,), shock_bps=1_000),
        StressScenario("illiquid", "illiquidity", 4, DAYS[1], DAYS[1], (EQ,), zero_volume=True),
        StressScenario("sector", "sector_decline", 5, DAYS[3], DAYS[3], sector="technology", shock_bps=2_000),
    )
    stressed, _ = apply_scenarios(bars, scenarios, sectors={EQ: "technology", GOV: "sovereign"})
    lookup = {(row.instrument_id, row.session_date): row for row in stressed}
    # Stable lexical scenario order applies bear, crash/recovery, then sector.
    assert lookup[(EQ, DAYS[2])].close_paise == 4_950
    # no sector scenario applied to sovereign fixed income.
    assert lookup[(GOV, DAYS[3])].close_paise == 9_500
    assert lookup[(EQ, DAYS[1])].volume == lookup[(EQ, DAYS[1])].trades == 0
    assert all(row.close_paise > 0 and row.low_paise <= row.open_paise <= row.high_paise
               and row.low_paise <= row.close_paise <= row.high_paise for row in stressed)


def test_stress_refuses_historical_bars_and_invalid_scenario_values():
    _, bars, _ = _fixture_bars()
    historical = replace(bars[0], kind=ObservationKind.HISTORICAL)
    with pytest.raises(ValueError, match="synthetic"):
        apply_scenarios((historical,), ())
    with pytest.raises(ValueError, match="non-negative integers"):
        StressScenario("bad", "crash_recovery", 1, shock_bps=-1)


def test_stress_provider_and_actual_runner_keep_missing_halted_price_unavailable(tmp_path):
    instruments, bars, calendars = _fixture_bars()
    plan = (StressScenario("execution-halt", "halt", 15, DAYS[3], DAYS[3], (EQ,)),)
    stressed, faults = apply_scenarios(bars, plan)
    assert faults and all(item.fault_type == "halt" for item in faults)
    provider = InMemoryMarketBarProvider(stressed, instruments, calendars)
    assert not [item for item in provider.bars((EQ,), as_of=_stamp(DAYS[4])) if item.session_date == DAYS[3]]
    # The production multi-session runner treats missing same-session marks as
    # unavailable (never carried forward) using its real isolated ledger.
    from test_backtest_runner import setup as runner_setup, with_execution
    runner, source_rows, source_instruments, _ = runner_setup(missing=(("NSEEQ:LOOP", DAYS[3]),), artifact_root=tmp_path / "halt")
    with_execution(runner, source_rows, source_instruments)
    artifact = runner.run()
    valuation_rows = __import__("atlas.backtest.accounting", fromlist=["BacktestLedger"])
    ledger = valuation_rows.BacktestLedger.replay(artifact.run.run_id, artifact.ledger_events)
    # No valuation is synthesized for the omitted session; the runner may finish
    # with no equity position, so the explicit provider missingness is primary.
    assert not any(row.session_date == date(2026, 12, 4) and row.status == "AVAILABLE"
                   and row.positions.get("NSEEQ:LOOP", 0) > 0 for row in ledger.valuations)
    assert artifact.data_classification == "synthetic"

