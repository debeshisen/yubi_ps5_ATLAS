"""Point-in-time orchestration for proposal-only ATLAS agents."""

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Sequence

from atlas.agents.allocator import AllocationProposal, PortfolioAllocationAgent
from atlas.agents.client_profiler import ClientProfile, ClientProfilingAgent
from atlas.agents.market_intelligence import MarketAnalysis, MarketIntelligenceAgent
from atlas.agents.rebalancer import RebalanceProposal, RebalancingAgent
from atlas.agents.risk_monitor import RiskAssessment, RiskMonitoringAgent
from atlas.market_data.models import MarketObservation
from atlas.market_data.provider import MarketDataProvider
from atlas.models import ClientMandate, Instrument, PortfolioSnapshot


@dataclass(frozen=True)
class ProposalReport:
    client_id: str
    expected_snapshot_version: int
    decision_timestamp: datetime
    client_profile: ClientProfile
    risk_profile: str
    current_allocation: Mapping[str, str]
    target_allocation: AllocationProposal
    recommended_instruments: tuple[tuple[str, str, str], ...]
    proposed_orders: RebalanceProposal
    market_analysis: MarketAnalysis
    risk_observations: RiskAssessment
    data_quality_and_provenance: tuple[tuple[str, str, str, str, tuple[str, ...]], ...]
    explanation: tuple[str, ...]
    used_synthetic_data: bool


class AgentOrchestrator:
    def __init__(self, *, profiling: ClientProfilingAgent | None = None,
                 intelligence: MarketIntelligenceAgent | None = None,
                 allocator: PortfolioAllocationAgent | None = None,
                 risk: RiskMonitoringAgent | None = None,
                 rebalancer: RebalancingAgent | None = None):
        self.profiling = profiling or ClientProfilingAgent()
        self.intelligence = intelligence or MarketIntelligenceAgent()
        self.allocator = allocator or PortfolioAllocationAgent()
        self.risk = risk or RiskMonitoringAgent()
        self.rebalancer = rebalancer or RebalancingAgent()

    def propose(self, mandate: ClientMandate, portfolio: PortfolioSnapshot,
                instruments: Sequence[Instrument], provider: MarketDataProvider, *, as_of: datetime) -> ProposalReport:
        if portfolio.client_id != mandate.client_id:
            raise ValueError("portfolio and mandate client IDs do not match")
        if portfolio.valuation_timestamp > as_of:
            raise ValueError("portfolio snapshot timestamp is after decision time")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        instrument_map = {item.instrument_id: item for item in instruments}
        if len(instrument_map) != len(instruments):
            raise ValueError("instrument IDs must be unique")
        eligible_ids = {iid for iid in instrument_map
                        if iid not in mandate.restricted_instruments
                        and (not mandate.permitted_instruments or iid in mandate.permitted_instruments)}
        needed = eligible_ids | set(portfolio.positions)
        observations = provider.observations(tuple(sorted(needed)), as_of=as_of)
        if any(row.observed_at > as_of or row.available_at is None or row.available_at > as_of for row in observations):
            raise ValueError("provider violated point-in-time market data contract")
        if any(row.instrument_id not in instrument_map for row in observations):
            raise ValueError("provider returned an observation for an unknown configured instrument")
        profile = self.profiling.profile(mandate)
        market = self.intelligence.analyze(_FixedObservationProvider(observations), tuple(sorted(needed)), as_of=as_of)
        allocation = self.allocator.allocate(mandate, instruments, observations=observations)
        risk = self.risk.assess(mandate, portfolio, instrument_map, observations, as_of=as_of)
        rebalance = self.rebalancer.propose(mandate, portfolio, allocation, instrument_map, observations, as_of=as_of)
        current = {bucket: "unavailable" for bucket in ("equity", "fixed_income", "alternatives", "cash", "other")}
        if risk.portfolio_value_rupees is not None:
            for bucket, value in risk.allocation_weights.items():
                current[bucket] = str(value)
        recommended = tuple((iid, str(weight), allocation.reasons[iid]) for iid, weight in allocation.target_weights.items())
        quality = tuple((row.instrument_id, row.source, row.kind.value, row.observed_at.isoformat(),
                         tuple(sorted(flag.value for flag in row.quality_flags))) for row in observations)
        explanations = tuple(profile.reasons) + (market.explanation,) + tuple(allocation.reasons.values()) + rebalance.reasons + risk.observations
        synthetic = any(row.kind.value == "synthetic" for row in observations)
        return ProposalReport(mandate.client_id, portfolio.version, as_of, profile, mandate.risk_profile,
                              current, allocation, recommended, rebalance, market, risk, quality,
                              explanations, synthetic)


class _FixedObservationProvider:
    """Internal adapter prevents repeat data retrieval and retains the point-in-time result."""
    def __init__(self, rows: tuple[MarketObservation, ...]):
        self.rows = rows

    def observations(self, instrument_ids, *, as_of):
        ids = set(instrument_ids)
        return tuple(row for row in self.rows if row.instrument_id in ids and row.observed_at <= as_of and row.available_at is not None and row.available_at <= as_of)
