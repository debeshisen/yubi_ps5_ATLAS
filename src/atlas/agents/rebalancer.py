"""Proposal-only integer-lot rebalance order generation."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from typing import Mapping

from atlas.agents.allocator import AllocationProposal
from atlas.agents.common import DataLineage, asset_bucket, instrument_values, lineage, price_rupees
from atlas.market_data.models import MarketObservation, QualityFlag
from atlas.models import ClientMandate, Instrument, Order, PortfolioSnapshot, Proposal


@dataclass(frozen=True)
class RebalanceProposal:
    proposal: Proposal | None
    orders: tuple[Order, ...]
    reasons: tuple[str, ...]
    drift_by_instrument: Mapping[str, Decimal]
    data_provenance: tuple[DataLineage, ...]
    used_synthetic_data: bool


class RebalancingAgent:
    def __init__(self, *, threshold: Decimal = Decimal("0.05")):
        if not isinstance(threshold, Decimal) or not threshold.is_finite() or threshold < 0 or threshold > 1:
            raise ValueError("threshold must be a Decimal in [0, 1]")
        self.threshold = threshold

    def propose(self, mandate: ClientMandate, portfolio: PortfolioSnapshot, allocation: AllocationProposal,
                instruments: Mapping[str, Instrument], rows: tuple[MarketObservation, ...], *, as_of: datetime) -> RebalanceProposal:
        if portfolio.client_id != mandate.client_id or allocation.client_id != mandate.client_id:
            raise ValueError("mandate, portfolio and allocation client IDs must match")
        if portfolio.valuation_timestamp > as_of:
            raise ValueError("portfolio snapshot is from after the decision timestamp")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        visible = tuple(row for row in rows if row.observed_at <= as_of and row.available_at is not None and row.available_at <= as_of)
        if len(visible) != len(rows):
            raise ValueError("rebalancer received future or not-yet-available observations")
        stale = [row.instrument_id for row in visible if as_of - row.observed_at > timedelta(days=7) or QualityFlag.STALE in row.quality_flags or QualityFlag.MISSING in row.quality_flags or QualityFlag.INVALID in row.quality_flags]
        if stale:
            return RebalanceProposal(None, (), (f"No orders proposed because observations are stale or quality-flagged: {', '.join(sorted(set(stale)))}.",), {}, lineage(visible), any(row.kind.value == "synthetic" for row in visible))
        values, total, unpriced = instrument_values(portfolio, instruments, visible)
        if unpriced or total <= 0:
            return RebalanceProposal(None, (), (f"No orders proposed because holdings cannot be fully valued: {', '.join(unpriced) or 'non-positive portfolio value'}.",), {}, lineage(visible), any(row.kind.value == "synthetic" for row in visible))
        prices = {row.instrument_id: price_rupees(row) for row in visible}
        current = {iid: value / total for iid, value in values.items()}
        current["CASH"] = (Decimal(portfolio.cash_paise) / 100) / total
        all_ids = set(iid for iid in allocation.target_weights if iid != "CASH") | set(current)
        drifts = {iid: allocation.target_weights.get(iid, Decimal(0)) - current.get(iid, Decimal(0)) for iid in sorted(all_ids)}
        cash_drift = allocation.target_weights.get("CASH", Decimal(0)) - current.get("CASH", Decimal(0))
        max_drift = max([abs(cash_drift), *(abs(value) for value in drifts.values())], default=Decimal(0))
        if max_drift <= self.threshold:
            return RebalanceProposal(None, (), (f"Maximum absolute allocation drift {max_drift} is within threshold {self.threshold}; no orders proposed.",), drifts, lineage(visible), any(row.kind.value == "synthetic" for row in visible))
        # Sell overweight holdings first, then buy underweight eligible positions.
        orders: list[Order] = []
        explanations: list[str] = [f"Maximum allocation drift {max_drift} exceeds threshold {self.threshold}."]
        for iid in sorted(all_ids):
            instrument = instruments.get(iid)
            if instrument is None or iid not in prices:
                continue
            drift = drifts[iid]
            target_value = allocation.target_weights.get(iid, Decimal(0)) * total
            current_value = values.get(iid, Decimal(0))
            delta = target_value - current_value
            price = prices[iid]
            raw_units = (abs(delta) / price).to_integral_value(rounding=ROUND_FLOOR)
            quantity = int(raw_units) // instrument.lot_size * instrument.lot_size
            if quantity <= 0:
                continue
            if delta < 0:
                quantity = min(quantity, portfolio.positions.get(iid, 0))
                quantity = quantity // instrument.lot_size * instrument.lot_size
                side = "SELL"
            else:
                side = "BUY"
                if mandate.permitted_instruments and iid not in mandate.permitted_instruments:
                    continue
                if iid in mandate.restricted_instruments:
                    continue
            if quantity:
                orders.append(Order(iid, side, quantity))
                explanations.append(f"{side} {quantity} units of {iid}: current weight {current.get(iid, Decimal(0))}, target {allocation.target_weights.get(iid, Decimal(0))}; integer lot rounding applied.")
        orders.sort(key=lambda order: (order.side != "SELL", order.instrument_id))
        proposal = None
        if orders:
            proposal = Proposal(mandate.client_id, portfolio.version, as_of, tuple(orders), "rebalancer", " ".join(explanations))
        else:
            explanations.append("No whole-lot order is feasible at current integer-paise prices; portfolio was not changed.")
        return RebalanceProposal(proposal, tuple(orders), tuple(explanations), drifts, lineage(visible), any(row.kind.value == "synthetic" for row in visible))
