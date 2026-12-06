"""Rule-based, explainable target allocation proposals."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from atlas.agents.common import DataLineage, asset_bucket, lineage
from atlas.market_data.models import MarketObservation
from atlas.models import ClientMandate, Instrument


@dataclass(frozen=True)
class AllocationProposal:
    client_id: str
    target_weights: Mapping[str, Decimal]
    bucket_weights: Mapping[str, Decimal]
    reasons: Mapping[str, str]
    fallback_used: bool
    market_data_provenance: tuple[DataLineage, ...]
    used_synthetic_data: bool


class PortfolioAllocationAgent:
    """Uses profile targets and equal-weights within each configured category."""

    _BASE = {
        "Conservative": {"equity": Decimal("0.20"), "fixed_income": Decimal("0.60"), "alternatives": Decimal("0.05"), "cash": Decimal("0.15")},
        "Moderate": {"equity": Decimal("0.50"), "fixed_income": Decimal("0.30"), "alternatives": Decimal("0.10"), "cash": Decimal("0.10")},
        "Aggressive": {"equity": Decimal("0.75"), "fixed_income": Decimal("0.15"), "alternatives": Decimal("0.05"), "cash": Decimal("0.05")},
    }

    def allocate(self, mandate: ClientMandate, instruments: Sequence[Instrument], *, observations: tuple[MarketObservation, ...] = ()) -> AllocationProposal:
        by_id = {item.instrument_id: item for item in instruments}
        if len(by_id) != len(instruments):
            raise ValueError("instrument IDs must be unique")
        eligible = [item for item in instruments if item.instrument_id not in mandate.restricted_instruments
                    and (not mandate.permitted_instruments or item.instrument_id in mandate.permitted_instruments)]
        provenance = lineage(observations)
        synthetic = any(row.kind.value == "synthetic" for row in observations)

        def cash_fallback(reason: str) -> AllocationProposal:
            return AllocationProposal(mandate.client_id, {"CASH": Decimal(1)},
                {"equity": Decimal(0), "fixed_income": Decimal(0), "alternatives": Decimal(0), "cash": Decimal(1)},
                {"CASH": reason}, True, provenance, synthetic)

        if not eligible:
            return cash_fallback("No eligible instrument is configured; retain value as cash pending mandate review.")
        members: dict[str, list[Instrument]] = {key: [] for key in ("equity", "fixed_income", "alternatives")}
        for instrument in eligible:
            bucket = asset_bucket(instrument)
            if bucket in members:
                members[bucket].append(instrument)
        target = dict(self._BASE[mandate.risk_profile])
        target["equity"] = min(target["equity"], mandate.maximum_equity_exposure)
        target["fixed_income"] = max(target["fixed_income"], mandate.minimum_fixed_income_exposure)
        target["cash"] = max(target["cash"], Decimal(mandate.minimum_liquidity_paise) / Decimal(mandate.initial_investment_paise))

        # Move excess out of optional categories to fit the cash floor; never reduce
        # the mandated fixed-income minimum. Equity may be reduced because its value
        # is a ceiling, not a minimum.
        excess = sum(target.values(), Decimal(0)) - Decimal(1)
        for bucket in ("alternatives", "equity", "fixed_income"):
            floor = mandate.minimum_fixed_income_exposure if bucket == "fixed_income" else Decimal(0)
            cut = min(max(Decimal(0), target[bucket] - floor), max(Decimal(0), excess))
            target[bucket] -= cut
            excess -= cut
        if excess > 0:
            return cash_fallback("Liquidity and hard fixed-income requirements leave no feasible profile allocation.")
        for bucket in members:
            if not members[bucket] and target[bucket] > 0:
                if bucket == "fixed_income" and mandate.minimum_fixed_income_exposure > 0:
                    return cash_fallback("No eligible fixed-income instrument is configured despite a mandate minimum.")
                target["cash"] += target[bucket]
                target[bucket] = Decimal(0)

        weights: dict[str, Decimal] = {}
        for bucket, instruments_in_bucket in members.items():
            if not instruments_in_bucket or target[bucket] == 0:
                continue
            per_instrument = target[bucket] / Decimal(len(instruments_in_bucket))
            if per_instrument > mandate.maximum_asset_concentration:
                if bucket == "fixed_income" and target[bucket] >= mandate.minimum_fixed_income_exposure > 0:
                    required_count = int((mandate.minimum_fixed_income_exposure / mandate.maximum_asset_concentration).to_integral_value(rounding="ROUND_CEILING")) if mandate.maximum_asset_concentration else len(instruments_in_bucket) + 1
                    if required_count > len(instruments_in_bucket):
                        return cash_fallback("Configured fixed-income instruments cannot meet the mandate minimum under the concentration cap.")
                # Reallocate any category value above the available concentration
                # capacity to cash. If this would breach a hard floor, return fallback.
                capacity = mandate.maximum_asset_concentration * len(instruments_in_bucket)
                if capacity < mandate.minimum_fixed_income_exposure and bucket == "fixed_income":
                    return cash_fallback("Fixed-income concentration capacity is below the mandate minimum.")
                allocated = min(target[bucket], capacity)
                per_instrument = allocated / Decimal(len(instruments_in_bucket))
                target["cash"] += target[bucket] - allocated
                target[bucket] = allocated
            for instrument in instruments_in_bucket:
                weights[instrument.instrument_id] = per_instrument
        weights["CASH"] = target["cash"]
        total = sum(weights.values(), Decimal(0))
        weights["CASH"] += Decimal(1) - total
        bucket_weights = {key: Decimal(0) for key in ("equity", "fixed_income", "alternatives", "cash")}
        reasons: dict[str, str] = {}
        for iid, weight in weights.items():
            if iid == "CASH":
                bucket_weights["cash"] = weight
                reasons[iid] = "Cash preserves the mandate liquidity floor and holds value that cannot be assigned within configured concentration limits."
            else:
                bucket = asset_bucket(by_id[iid])
                bucket_weights[bucket] += weight
                reasons[iid] = f"Equal-weight profile allocation to {bucket}; eligible under the mandate and limited to {mandate.maximum_asset_concentration} per instrument."
        if sum(weights.values(), Decimal(0)) != Decimal(1):
            raise AssertionError("allocation weights must sum exactly to one")
        if bucket_weights["equity"] > mandate.maximum_equity_exposure:
            return cash_fallback("Available instrument concentration capacity cannot satisfy the equity cap safely.")
        if bucket_weights["fixed_income"] < mandate.minimum_fixed_income_exposure:
            return cash_fallback("Available instrument concentration capacity cannot satisfy the fixed-income minimum safely.")
        if bucket_weights["cash"] < Decimal(mandate.minimum_liquidity_paise) / Decimal(mandate.initial_investment_paise):
            return cash_fallback("Available profile targets cannot satisfy the mandate liquidity floor.")
        return AllocationProposal(mandate.client_id, weights, bucket_weights, reasons, False, provenance, synthetic)
