from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from atlas.agents.allocator import PortfolioAllocationAgent
from atlas.agents.client_profiler import ClientProfilingAgent
from atlas.agents.market_intelligence import MarketIntelligenceAgent
from atlas.agents.orchestrator import AgentOrchestrator
from atlas.agents.rebalancer import RebalancingAgent
from atlas.agents.risk_monitor import RiskMonitoringAgent
from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.store import InMemoryMarketDataStore
from atlas.market_data.synthetic import SyntheticMarketDataProvider
from atlas.models import ClientMandate, Instrument, PortfolioSnapshot

UTC = timezone.utc
AS_OF = datetime(2025, 1, 31, 23, 0, tzinfo=UTC)


def setup_market(settings, *, sessions=25, seed=9):
    instruments = instruments_from_settings(settings)
    dates = tuple(datetime(2025, 1, 1, 9, tzinfo=UTC) + timedelta(days=i) for i in range(sessions))
    generated = SyntheticMarketDataProvider(instruments, seed=seed).generate(dates)
    provider = InMemoryMarketDataStore(generated.observations, {item.instrument_id: item for item in instruments})
    return instruments, generated, provider


def test_profiling_preserves_mandate_and_exposes_constraints(settings):
    mandate = generate_client_mandates(settings)[0]
    before = deepcopy(mandate)
    profile = ClientProfilingAgent().profile(mandate)
    assert mandate == before
    assert profile.risk_profile == mandate.risk_profile
    assert profile.liquidity_floor_paise == mandate.minimum_liquidity_paise
    assert profile.restricted_instruments == ()
    assert profile.reasons


@pytest.mark.parametrize("risk", ["Conservative", "Moderate", "Aggressive"])
def test_allocation_profiles_obey_caps_and_sum_to_one(settings, risk):
    mandate = next(x for x in generate_client_mandates(settings) if x.risk_profile == risk)
    instruments = instruments_from_settings(settings)
    allocation = PortfolioAllocationAgent().allocate(mandate, instruments)
    assert sum(allocation.target_weights.values(), Decimal(0)) == Decimal(1)
    assert allocation.bucket_weights["equity"] <= mandate.maximum_equity_exposure
    assert allocation.bucket_weights["fixed_income"] >= mandate.minimum_fixed_income_exposure
    assert not allocation.fallback_used
    assert all(weight <= mandate.maximum_asset_concentration for iid, weight in allocation.target_weights.items() if iid != "CASH")
    assert all(iid not in mandate.restricted_instruments for iid in allocation.target_weights)
    assert all(allocation.reasons.values())


def test_expanded_synthetic_universe_supports_feasible_profile_allocations(settings):
    instruments = instruments_from_settings(settings)
    assert sum(item.asset_class == "EQUITY" for item in instruments) >= 5
    assert sum(item.asset_class in {"GOVERNMENT_SECURITY", "TREASURY_BILL"} for item in instruments) >= 5
    for risk in ("Conservative", "Moderate", "Aggressive"):
        mandate = next(item for item in generate_client_mandates(settings) if item.risk_profile == risk)
        allocation = PortfolioAllocationAgent().allocate(mandate, instruments)
        assert not allocation.fallback_used
        assert allocation.bucket_weights["fixed_income"] >= mandate.minimum_fixed_income_exposure


def test_allocation_excludes_restricted_and_not_permitted_instruments(settings):
    instruments = instruments_from_settings(settings)
    base = generate_client_mandates(settings)[0]
    restricted = instruments[0].instrument_id
    mandate = ClientMandate(**{**base.__dict__, "permitted_instruments": frozenset(i.instrument_id for i in instruments if i.instrument_id != restricted),
                              "restricted_instruments": frozenset({restricted})})
    result = PortfolioAllocationAgent().allocate(mandate, instruments)
    assert restricted not in result.target_weights
    assert "CASH" in result.target_weights


def test_market_intelligence_marks_synthetic_and_does_not_claim_historical_performance(settings):
    instruments, generated, provider = setup_market(settings)
    analysis = MarketIntelligenceAgent(minimum_returns=3).analyze(provider, [instruments[0].instrument_id], as_of=AS_OF)
    item = analysis.instruments[0]
    assert analysis.used_synthetic_data
    assert item.cumulative_return is None
    assert item.annualized_volatility is None
    assert item.regime == "insufficient_data"
    assert "not reported as historical performance" in item.explanations[0]
    assert item.provenance[0].kind == "synthetic"


def test_market_intelligence_historical_returns_volatility_regime_and_correlation(settings):
    instruments, synthetic, _ = setup_market(settings)
    historical_instruments = [next(item for item in instruments if item.asset_class == "EQUITY"),
        Instrument("NSE_TEST_EQUITY_02", "EQUITY", "INR", 1, "liquid", "TEST_ISSUER", "banking", "test_fixture")]
    ids = [item.instrument_id for item in historical_instruments]
    rows = []
    for index in range(8):
        session = datetime(2025, 1, 2, 9, tzinfo=UTC) + timedelta(days=index)
        for instrument in historical_instruments:
            value = (100_000 + index * 2000) if instrument.instrument_id == ids[0] else (200_000 + index * 3600)
            rows.append(MarketObservation(instrument.instrument_id, session, session + timedelta(hours=1), value,
                "INR", "paise_per_unit", "verified_fixture", ObservationKind.HISTORICAL,
                {"source_url": "fixture://not-production", "record": str(index)}, frozenset({QualityFlag.VERIFIED})))
    provider = InMemoryMarketDataStore(rows, {item.instrument_id: item for item in (*instruments, historical_instruments[1])})
    analysis = MarketIntelligenceAgent(minimum_returns=3, stale_after=timedelta(days=30)).analyze(provider, ids, as_of=AS_OF)
    assert all(item.cumulative_return is not None and item.annualized_volatility is not None for item in analysis.instruments)
    assert analysis.correlations
    assert not analysis.used_synthetic_data
    assert analysis.instruments[0].regime == "uptrend"


def test_market_intelligence_handles_missing_and_stale_data(settings):
    instruments, _, provider = setup_market(settings, sessions=2)
    analysis = MarketIntelligenceAgent(minimum_returns=3, stale_after=timedelta(days=2)).analyze(provider,
        [instruments[0].instrument_id, instruments[1].instrument_id], as_of=datetime(2025, 2, 1, tzinfo=UTC))
    assert all(item.regime == "insufficient_data" for item in analysis.instruments)
    absent_provider = InMemoryMarketDataStore((), {item.instrument_id: item for item in instruments})
    absent = MarketIntelligenceAgent().analyze(absent_provider, [instruments[0].instrument_id], as_of=AS_OF)
    assert absent.instruments[0].observation_count == 0


def test_allocation_is_reproducible():
    from atlas.clients import generate_client_mandates
    settings_path = __import__("pathlib").Path(__file__).resolve().parents[1] / "config" / "settings.yaml"
    from atlas.config import load_settings
    settings = load_settings(settings_path)
    mandate = generate_client_mandates(settings)[1]
    instruments = instruments_from_settings(settings)
    agent = PortfolioAllocationAgent()
    assert agent.allocate(mandate, instruments) == agent.allocate(mandate, instruments)


def test_risk_is_explicit_when_prices_or_historical_returns_missing(settings):
    instruments = instruments_from_settings(settings)
    mandate = generate_client_mandates(settings)[1]
    portfolio = PortfolioSnapshot(mandate.client_id, 8, 1_000_000, {instruments[0].instrument_id: 2}, AS_OF - timedelta(days=1))
    assessment = RiskMonitoringAgent().assess(mandate, portfolio, {x.instrument_id: x for x in instruments}, (), as_of=AS_OF)
    assert assessment.portfolio_value_rupees is None
    assert assessment.concentration is None
    assert assessment.volatility is None
    assert assessment.unpriced_instruments == (instruments[0].instrument_id,)


def test_rebalancer_threshold_and_integer_lots(settings):
    instruments = instruments_from_settings(settings)
    mandate = generate_client_mandates(settings)[2]
    instrument_map = {item.instrument_id: item for item in instruments}
    sessions = (datetime(2025, 1, 2, 9, tzinfo=UTC), datetime(2025, 1, 3, 9, tzinfo=UTC))
    rows = tuple(MarketObservation(item.instrument_id, session, session + timedelta(hours=7), 10_000,
                 "INR", "paise_per_unit", "synthetic-test", ObservationKind.SYNTHETIC,
                 {"seed": "4"}, frozenset({QualityFlag.SYNTHETIC})) for item in instruments for session in sessions)
    # Initial cash value is materially different from target weights so a rebalance is due.
    portfolio = PortfolioSnapshot(mandate.client_id, 7, 200_000, {}, sessions[-1])
    allocation = PortfolioAllocationAgent().allocate(mandate, instruments, observations=rows)
    low_threshold = RebalancingAgent(threshold=Decimal("0.01"))
    result = low_threshold.propose(mandate, portfolio, allocation, instrument_map, rows, as_of=sessions[-1] + timedelta(hours=8))
    assert result.proposal is not None
    assert all(order.quantity > 0 and isinstance(order.quantity, int) for order in result.orders)
    assert result.proposal.expected_snapshot_version == 7
    assert result.proposal.client_id == mandate.client_id
    assert all(reason for reason in result.reasons)
    within = RebalancingAgent(threshold=Decimal("1")).propose(mandate, portfolio, allocation, instrument_map, rows, as_of=sessions[-1] + timedelta(hours=8))
    assert within.proposal is None


def test_orchestrator_version_provenance_and_no_mutation(settings):
    instruments, _, provider = setup_market(settings, sessions=31)
    mandate = generate_client_mandates(settings)[3]
    portfolio = PortfolioSnapshot(mandate.client_id, 42, mandate.initial_investment_paise, {}, AS_OF - timedelta(days=1))
    mandate_before, portfolio_before = deepcopy(mandate), deepcopy(portfolio)
    report = AgentOrchestrator().propose(mandate, portfolio, instruments, provider, as_of=AS_OF)
    assert report.expected_snapshot_version == portfolio.version
    assert report.client_id == mandate.client_id
    assert report.used_synthetic_data
    assert report.data_quality_and_provenance
    assert report.recommended_instruments and all(reason for _, _, reason in report.recommended_instruments)
    assert report.market_analysis.used_synthetic_data
    assert mandate == mandate_before and portfolio == portfolio_before


def test_orchestrator_rejects_future_provider_rows(settings):
    instruments = instruments_from_settings(settings)
    mandate = generate_client_mandates(settings)[0]
    portfolio = PortfolioSnapshot(mandate.client_id, 0, mandate.initial_investment_paise, {}, AS_OF)

    class RogueProvider:
        def observations(self, instrument_ids, *, as_of):
            instrument = instruments[0]
            return (MarketObservation(instrument.instrument_id, as_of + timedelta(days=1), as_of + timedelta(days=2), 100_000,
                    "INR", "paise_per_unit", "rogue", ObservationKind.HISTORICAL, {"origin": "test"}),)

    with pytest.raises(ValueError, match="point-in-time"):
        AgentOrchestrator().propose(mandate, portfolio, instruments, RogueProvider(), as_of=AS_OF)


def test_rebalancer_refuses_stale_and_unknown_valuation(settings):
    instruments = instruments_from_settings(settings)
    mandate = generate_client_mandates(settings)[0]
    allocation = PortfolioAllocationAgent().allocate(mandate, instruments)
    portfolio = PortfolioSnapshot(mandate.client_id, 0, mandate.initial_investment_paise, {instruments[0].instrument_id: 1}, AS_OF)
    result = RebalancingAgent().propose(mandate, portfolio, allocation, {item.instrument_id: item for item in instruments}, (), as_of=AS_OF)
    assert result.proposal is None
    assert "cannot be fully valued" in result.reasons[0]
    with pytest.raises(ValueError, match="after the decision"):
        RebalancingAgent().propose(mandate, portfolio, allocation, {item.instrument_id: item for item in instruments}, (), as_of=AS_OF - timedelta(days=1))


def test_rebalancer_refuses_stale_and_future_market_observations(settings):
    instruments = instruments_from_settings(settings)
    mandate = generate_client_mandates(settings)[2]
    allocation = PortfolioAllocationAgent().allocate(mandate, instruments)
    portfolio = PortfolioSnapshot(mandate.client_id, 2, 10_000_000, {}, AS_OF - timedelta(days=1))
    instrument_map = {item.instrument_id: item for item in instruments}
    stale = MarketObservation(instruments[0].instrument_id, AS_OF - timedelta(days=20), AS_OF - timedelta(days=19),
        100_000, "INR", "paise_per_unit", "test", ObservationKind.HISTORICAL, {"fixture": "stale"})
    stale_result = RebalancingAgent().propose(mandate, portfolio, allocation, instrument_map, (stale,), as_of=AS_OF)
    assert stale_result.proposal is None
    assert "stale" in stale_result.reasons[0]
    future = MarketObservation(instruments[0].instrument_id, AS_OF + timedelta(days=1), AS_OF + timedelta(days=2),
        100_000, "INR", "paise_per_unit", "test", ObservationKind.HISTORICAL, {"fixture": "future"})
    with pytest.raises(ValueError, match="future"):
        RebalancingAgent().propose(mandate, portfolio, allocation, instrument_map, (future,), as_of=AS_OF)
