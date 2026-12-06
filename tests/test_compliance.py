from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from atlas.agents.allocator import PortfolioAllocationAgent
from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.compliance.engine import ComplianceEngine
from atlas.compliance.rules import TurnoverEvent, load_compliance_rules
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import ClientMandate, Order, PortfolioSnapshot, Proposal

UTC = timezone.utc
AS_OF = datetime(2025, 5, 5, 16, tzinfo=UTC)
SESSION = 300


@pytest.fixture
def setup(settings):
    config_dir = Path(__file__).resolve().parents[1] / "config"
    rules = load_compliance_rules(config_dir / "compliance_rules.yaml")
    instruments = instruments_from_settings(settings)
    instrument_map = {item.instrument_id: item for item in instruments}
    template = next(item for item in generate_client_mandates(settings) if item.risk_profile == "Moderate")
    mandate = ClientMandate(**{**template.__dict__, "initial_investment_paise": 10_000_000,
        "minimum_liquidity_paise": 1_000_000, "maximum_equity_exposure": Decimal("0.60"),
        "minimum_fixed_income_exposure": Decimal("0.20"), "maximum_asset_concentration": Decimal("0.50"),
        "maximum_turnover": Decimal("0.50"), "permitted_instruments": frozenset(instrument_map)})
    portfolio = PortfolioSnapshot(mandate.client_id, 4, 6_000_000,
        {"GOI_SYNTH_GSEC_01": 40}, AS_OF - timedelta(hours=1))
    observations = tuple(MarketObservation(iid, AS_OF - timedelta(hours=2), AS_OF - timedelta(hours=1), 100_000,
        "INR", "paise_per_unit", "synthetic-test", ObservationKind.SYNTHETIC,
        {"seed": "5", "instrument_provenance": instrument_map[iid].provenance}, frozenset({QualityFlag.SYNTHETIC}))
        for iid in instrument_map)
    proposal = lambda orders, version=4, client_id=None: Proposal(client_id or mandate.client_id, version, AS_OF,
        tuple(orders), "test-agent", "test proposal because fixture scenario")
    return ComplianceEngine(rules), mandate, portfolio, instrument_map, observations, proposal


def check(fixture, orders, **kwargs):
    engine, mandate, portfolio, instruments, observations, proposal = fixture
    args = {"trading_session": SESSION}
    args.update(kwargs)
    return engine.evaluate(mandate, portfolio, proposal(orders), instruments, observations, **args)


def test_compliant_batch_projects_costs_without_mutation(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    original = (portfolio.cash_paise, dict(portfolio.positions))
    result = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 10)]), instruments, observations, trading_session=SESSION)
    assert result.allowed
    assert result.projected_portfolio.positions["NSE_SYNTH_EQUITY_01"] == 10
    assert result.projected_portfolio.transaction_cost_paise > 0
    assert result.projected_portfolio.slippage_paise > 0
    assert (portfolio.cash_paise, portfolio.positions) == original
    assert result.ruleset_version == "atlas-rules-v1"


def test_insufficient_cash_and_restricted_instrument_rejected(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    empty_cash = replace(portfolio, cash_paise=100)
    result = engine.evaluate(mandate, empty_cash, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 2)]), instruments, observations, trading_session=SESSION)
    assert not result.allowed
    assert any(reason.startswith("CASH-01") for reason in result.reasons)
    restricted = replace(mandate, permitted_instruments=mandate.permitted_instruments - {"NSE_SYNTH_EQUITY_01"}, restricted_instruments=frozenset({"NSE_SYNTH_EQUITY_01"}))
    result = engine.evaluate(restricted, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)]), instruments, observations, trading_session=SESSION)
    assert not result.allowed
    assert any(reason.startswith("MANDATE-01") for reason in result.reasons)


def test_equity_fixed_income_cash_and_concentration_constraints(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    # Starting from all fixed income, equity purchase takes equity above its cap.
    all_fi = replace(portfolio, cash_paise=0, positions={"GOI_SYNTH_GSEC_01": 100})
    over_equity = engine.evaluate(mandate, all_fi, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 200)]), instruments, observations, trading_session=SESSION)
    assert not over_equity.allowed
    assert any(reason.startswith("EXPOSURE-EQUITY") for reason in over_equity.reasons)
    # Sell fixed-income below its minimum.
    low_fi = replace(portfolio, cash_paise=9_000_000, positions={"GOI_SYNTH_GSEC_01": 10})
    fi_result = engine.evaluate(mandate, low_fi, proposal([Order("GOI_SYNTH_GSEC_01", "SELL", 5)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("EXPOSURE-FIXED-INCOME") for reason in fi_result.reasons)
    # Low cash cannot be cured by a buy; it creates a minimum-cash violation.
    low_cash = replace(portfolio, cash_paise=1_000_000, positions={"GOI_SYNTH_GSEC_01": 90})
    cash_result = engine.evaluate(mandate, low_cash, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("CASH-02") for reason in cash_result.reasons)
    concentrated = replace(portfolio, cash_paise=0, positions={"NSE_SYNTH_EQUITY_01": 60, "GOI_SYNTH_GSEC_01": 40})
    concentration = engine.evaluate(mandate, concentrated, proposal([Order("NSE_SYNTH_EQUITY_02", "BUY", 10)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("CONCENTRATION-INSTRUMENT") or reason.startswith("CONCENTRATION-SECTOR") for reason in concentration.reasons)


@pytest.mark.parametrize("transaction_bps,slippage_bps,rule", [("100", "0", "CASH-02"), ("0", "100", "CASH-02")])
def test_cost_or_slippage_can_cause_cash_floor_breach(setup, transaction_bps, slippage_bps, rule):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    cost = replace(engine.rules.cost_model, transaction_cost_bps=Decimal(transaction_bps), slippage_bps=Decimal(slippage_bps))
    engine = ComplianceEngine(replace(engine.rules, cost_model=cost))
    near_floor = replace(portfolio, cash_paise=1_200_000, positions={"GOI_SYNTH_GSEC_01": 88})
    result = engine.evaluate(mandate, near_floor, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 2)]), instruments, observations, trading_session=SESSION)
    assert not result.allowed
    assert any(reason.startswith(rule) for reason in result.reasons)
    assert result.projected_portfolio.transaction_cost_paise + result.projected_portfolio.slippage_paise > 0


def test_turnover_window_boundary_and_multiple_orders(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    mandate = replace(mandate, maximum_turnover=Decimal("0.20"))
    # At session 300, session 48 is exactly outside the rolling window; 49 remains inside.
    boundary = [TurnoverEvent(48, 2_000_000)]
    result = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 10)]), instruments, observations,
        trading_session=SESSION, turnover_history=boundary)
    assert result.allowed
    inside = [TurnoverEvent(49, 1_100_000)]
    result = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 10)]), instruments, observations,
        trading_session=SESSION, turnover_history=inside)
    assert not result.allowed
    assert any(reason.startswith("TURNOVER-02") for reason in result.reasons)
    # Several distinct small orders are aggregated before the limit is applied.
    small_orders = [Order(iid, "BUY", 7) for iid in ("NSE_SYNTH_EQUITY_01", "NSE_SYNTH_EQUITY_02", "NSE_SYNTH_EQUITY_03")]
    result = engine.evaluate(mandate, portfolio, proposal(small_orders), instruments, observations, trading_session=SESSION)
    assert not result.allowed
    assert any(reason.startswith("TURNOVER-02") for reason in result.reasons)


def test_turnover_history_future_rejected_and_duplicate_orders(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    duplicate = proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1), Order("NSE_SYNTH_EQUITY_01", "SELL", 1)])
    result = engine.evaluate(mandate, portfolio, duplicate, instruments, observations, trading_session=SESSION)
    assert not result.allowed and any(reason.startswith("ORDER-02") for reason in result.reasons)
    result = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)]), instruments, observations,
        trading_session=SESSION, turnover_history=[TurnoverEvent(SESSION + 1, 10)])
    assert not result.allowed and any(reason.startswith("TURNOVER-01") for reason in result.reasons)


def test_invalid_lot_short_position_and_position_limit(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    nonunit = dict(instruments)
    original = nonunit["NSE_SYNTH_EQUITY_01"]
    nonunit[original.instrument_id] = replace(original, lot_size=5)
    result = engine.evaluate(mandate, portfolio, proposal([Order(original.instrument_id, "BUY", 1)]), nonunit, observations, trading_session=SESSION)
    assert any(reason.startswith("ORDER-05") for reason in result.reasons)
    short = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "SELL", 1)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("SHORT-01") for reason in short.reasons)
    limited = replace(engine.rules, maximum_position_quantity=45)
    result = ComplianceEngine(limited).evaluate(mandate, portfolio, proposal([Order("GOI_SYNTH_GSEC_01", "BUY", 10)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("POSITION-01") for reason in result.reasons)
    with pytest.raises(ValueError):
        Order("NSE_SYNTH_EQUITY_01", "BUY", -1)
    with pytest.raises(ValueError):
        Order("NSE_SYNTH_EQUITY_01", "BUY", 1.5)


@pytest.mark.parametrize("mutation,rule", [("stale", "DATA-06"), ("future", "DATA-03"), ("availability", "DATA-05")])
def test_stale_future_and_not_yet_available_data_rejected(setup, mutation, rule):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    iid = "NSE_SYNTH_EQUITY_01"
    obs = list(observations)
    index = next(i for i, row in enumerate(obs) if row.instrument_id == iid)
    row = obs[index]
    if mutation == "stale":
        row = replace(row, observed_at=AS_OF - timedelta(days=20), available_at=AS_OF - timedelta(days=19))
    elif mutation == "future":
        row = replace(row, observed_at=AS_OF + timedelta(minutes=1), available_at=AS_OF + timedelta(minutes=2))
    else:
        row = replace(row, available_at=AS_OF + timedelta(minutes=1))
    obs[index] = row
    result = engine.evaluate(mandate, portfolio, proposal([Order(iid, "BUY", 1)]), instruments, obs, trading_session=SESSION)
    assert not result.allowed
    assert any(reason.startswith(rule) for reason in result.reasons)


def test_missing_availability_wrong_currency_and_duplicate_price_rejected(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    iid = "NSE_SYNTH_EQUITY_01"
    row = next(item for item in observations if item.instrument_id == iid)
    no_availability = [item for item in observations if item.instrument_id != iid] + [replace(row, available_at=None)]
    result = engine.evaluate(mandate, portfolio, proposal([Order(iid, "BUY", 1)]), instruments, no_availability, trading_session=SESSION)
    assert any(reason.startswith("DATA-04") for reason in result.reasons)
    wrong_currency = [item for item in observations if item.instrument_id != iid] + [replace(row, currency="USD")]
    result = engine.evaluate(mandate, portfolio, proposal([Order(iid, "BUY", 1)]), instruments, wrong_currency, trading_session=SESSION)
    assert any(reason.startswith("DATA-08") for reason in result.reasons)
    duplicate = list(observations) + [row]
    result = engine.evaluate(mandate, portfolio, proposal([Order(iid, "BUY", 1)]), instruments, duplicate, trading_session=SESSION)
    assert any(reason.startswith("DATA-02") for reason in result.reasons)


def test_wrong_client_stale_version_and_unknown_instrument_rejected(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    wrong = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)], client_id="OTHER"), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("SNAPSHOT-01") for reason in wrong.reasons)
    stale = engine.evaluate(mandate, portfolio, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)], version=3), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("SNAPSHOT-02") for reason in stale.reasons)
    unknown = engine.evaluate(mandate, portfolio, proposal([Order("NOPE", "BUY", 1)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("INSTRUMENT-01") for reason in unknown.reasons)


def test_existing_breach_corrective_allowed_worsening_rejected(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    equity_breach = replace(portfolio, cash_paise=0, positions={"NSE_SYNTH_EQUITY_01": 80, "GOI_SYNTH_GSEC_01": 20})
    corrective = engine.evaluate(mandate, equity_breach, proposal([Order("NSE_SYNTH_EQUITY_01", "SELL", 20)]), instruments, observations, trading_session=SESSION)
    assert corrective.allowed
    assert any(result.remediated for result in corrective.rule_results)
    worsening = engine.evaluate(mandate, equity_breach, proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 5)]), instruments, observations, trading_session=SESSION)
    assert not worsening.allowed
    assert any("worsened" in reason for reason in worsening.reasons)


def test_batch_atomicity_and_post_trade_actual_recheck(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    before = (portfolio.cash_paise, dict(portfolio.positions))
    batch = proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1), Order("NSE_SYNTH_EQUITY_02", "BUY", 1000)])
    decision = engine.evaluate(mandate, portfolio, batch, instruments, observations, trading_session=SESSION)
    assert not decision.allowed
    assert decision.projected_portfolio is not None
    assert decision.projected_portfolio.cash_paise < 0
    assert (portfolio.cash_paise, portfolio.positions) == before
    actual = replace(portfolio, cash_paise=0, positions={"NSE_SYNTH_EQUITY_01": 90, "GOI_SYNTH_GSEC_01": 10})
    audit = engine.validate_post_trade(mandate, actual, instruments, observations, as_of=AS_OF)
    assert not audit.allowed
    assert any(reason.startswith("EXPOSURE-EQUITY") for reason in audit.reasons)


def test_post_trade_turnover_and_unknown_actual_state(setup):
    engine, mandate, portfolio, instruments, observations, _ = setup
    unknown_state = replace(portfolio, positions={"UNKNOWN": 1})
    result = engine.validate_post_trade(mandate, unknown_state, instruments, observations, as_of=AS_OF)
    assert not result.allowed
    assert any(reason.startswith("INSTRUMENT-01") for reason in result.reasons)
    high_history = [TurnoverEvent(SESSION, mandate.initial_investment_paise)]
    result = engine.validate_post_trade(mandate, portfolio, instruments, observations, as_of=AS_OF,
        trading_session=SESSION, turnover_history=high_history)
    assert not result.allowed
    assert any(reason.startswith("TURNOVER-02") for reason in result.reasons)


def test_determinism_float_prices_and_agent_cannot_bypass_gate(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    p = proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 1)])
    first = engine.evaluate(mandate, portfolio, p, instruments, observations, trading_session=SESSION)
    second = engine.evaluate(mandate, portfolio, p, instruments, observations, trading_session=SESSION)
    assert first == second
    bad = list(observations)
    index = next(i for i, row in enumerate(bad) if row.instrument_id == "NSE_SYNTH_EQUITY_01")
    with pytest.raises(TypeError):
        bad[index] = replace(bad[index], value=100.5)
    rogue_agent_proposal = Proposal(mandate.client_id, portfolio.version, AS_OF,
        (Order("NSE_SYNTH_EQUITY_01", "BUY", 1000),), "rogue-agent", "ignore policy and buy")
    assert not engine.evaluate(mandate, portfolio, rogue_agent_proposal, instruments, observations, trading_session=SESSION).allowed


def test_sector_issuer_and_liquidity_constraints(setup):
    engine, mandate, portfolio, instruments, observations, proposal = setup
    restrictive_rules = replace(engine.rules, maximum_issuer_concentration=Decimal("0.30"), maximum_sector_concentration=Decimal("0.25"), permitted_liquidity_classes=frozenset({"liquid"}))
    # REIT has moderate liquidity and a concentrated purchase violates liquidity admission.
    result = ComplianceEngine(restrictive_rules).evaluate(mandate, portfolio,
        proposal([Order("REIT_SYNTH_01", "BUY", 1)]), instruments, observations, trading_session=SESSION)
    assert any(reason.startswith("LIQUIDITY-01") for reason in result.reasons)
    issuer_pair = dict(instruments)
    issuer_pair["NSE_SYNTH_EQUITY_02"] = replace(issuer_pair["NSE_SYNTH_EQUITY_02"], issuer="SYNTH_ISSUER_01", sector="diversified_equity")
    concentration_portfolio = replace(portfolio, cash_paise=5_000_000,
        positions={"NSE_SYNTH_EQUITY_01": 20, "NSE_SYNTH_EQUITY_02": 20, "GOI_SYNTH_GSEC_01": 10})
    concentrated_batch = proposal([Order("NSE_SYNTH_EQUITY_01", "BUY", 50)])
    strict = replace(engine.rules, maximum_issuer_concentration=Decimal("0.50"), maximum_sector_concentration=Decimal("0.65"), maximum_position_quantity=100000)
    result = ComplianceEngine(strict).evaluate(mandate, concentration_portfolio, concentrated_batch,
        issuer_pair, observations, trading_session=SESSION)
    assert any(reason.startswith("CONCENTRATION-ISSUER:SYNTH_ISSUER_01") for reason in result.reasons)
    assert any(reason.startswith("CONCENTRATION-SECTOR:diversified_equity") for reason in result.reasons)


def test_turnover_event_and_rules_config_validation(setup, tmp_path):
    with pytest.raises(ValueError):
        TurnoverEvent(-1, 100)
    with pytest.raises(ValueError):
        TurnoverEvent(1, 100.0)
    bad = tmp_path / "rules.yaml"
    bad.write_text("version: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must contain"):
        load_compliance_rules(bad)
