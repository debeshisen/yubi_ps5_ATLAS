"""Historical-only descriptive market statistics and simple regime labels."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Mapping, Sequence

from atlas.agents.common import DataLineage, lineage, price_rupees
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.provider import MarketDataProvider


@dataclass(frozen=True)
class InstrumentMarketAnalysis:
    instrument_id: str
    observation_count: int
    return_count: int
    latest_observed_at: datetime | None
    latest_available_at: datetime | None
    cumulative_return: Decimal | None
    annualized_volatility: Decimal | None
    regime: str
    explanations: tuple[str, ...]
    data_kinds: tuple[str, ...]
    provenance: tuple[DataLineage, ...]


@dataclass(frozen=True)
class MarketAnalysis:
    as_of: datetime
    instruments: tuple[InstrumentMarketAnalysis, ...]
    correlations: Mapping[tuple[str, str], Decimal]
    correlation_coverage: Mapping[tuple[str, str], int]
    explanation: str
    used_synthetic_data: bool


class MarketIntelligenceAgent:
    def __init__(self, *, lookback: timedelta = timedelta(days=365), minimum_returns: int = 3, annualization_sessions: int = 252, stale_after: timedelta = timedelta(days=7)):
        if lookback.total_seconds() <= 0 or stale_after.total_seconds() < 0:
            raise ValueError("lookback must be positive and stale_after non-negative")
        if minimum_returns < 2 or annualization_sessions <= 0:
            raise ValueError("minimum_returns must be >= 2 and annualization_sessions positive")
        self.lookback = lookback
        self.minimum_returns = minimum_returns
        self.annualization_sessions = annualization_sessions
        self.stale_after = stale_after

    def analyze(self, provider: MarketDataProvider, instrument_ids: Sequence[str], *, as_of: datetime) -> MarketAnalysis:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        rows = provider.observations(instrument_ids, as_of=as_of)
        if any(row.observed_at > as_of or row.available_at is None or row.available_at > as_of for row in rows):
            raise ValueError("provider returned future or unavailable observations")
        threshold = as_of - self.lookback
        by_id: dict[str, list[MarketObservation]] = {iid: [] for iid in instrument_ids}
        for row in rows:
            if (row.observed_at >= threshold and QualityFlag.MISSING not in row.quality_flags
                    and QualityFlag.STALE not in row.quality_flags and QualityFlag.INVALID not in row.quality_flags):
                by_id.setdefault(row.instrument_id, []).append(row)
        analyses = []
        return_series: dict[str, dict[datetime, Decimal]] = {}
        for iid in instrument_ids:
            history = sorted(by_id.get(iid, []), key=lambda row: row.observed_at)
            # A descriptive historical return/volatility estimate requires historical provenance.
            historical = [row for row in history if row.kind is ObservationKind.HISTORICAL]
            kinds = tuple(sorted({row.kind.value for row in history}))
            explanations: list[str] = []
            cumulative = volatility = None
            rets: dict[datetime, Decimal] = {}
            if len(historical) >= 2:
                prices = [(row.observed_at, price_rupees(row)) for row in historical]
                for (previous_at, previous), (current_at, current) in zip(prices, prices[1:]):
                    if previous > 0:
                        rets[current_at] = current / previous - Decimal(1)
                if rets:
                    cumulative = prices[-1][1] / prices[0][1] - Decimal(1)
                if len(rets) >= self.minimum_returns:
                    values = list(rets.values())
                    mean = sum(values, Decimal(0)) / Decimal(len(values))
                    variance = sum(((value - mean) ** 2 for value in values), Decimal(0)) / Decimal(len(values) - 1)
                    with localcontext() as ctx:
                        ctx.prec = 36
                        volatility = (variance * Decimal(self.annualization_sessions)).sqrt()
                    regime = self._regime(cumulative, volatility)
                    explanations.append(f"Historical descriptive regime '{regime}' uses {len(rets)} observed returns; it is not a forecast.")
                else:
                    regime = "insufficient_data"
                    explanations.append(f"Need at least {self.minimum_returns} historical returns; found {len(rets)}.")
            else:
                regime = "insufficient_data"
                explanations.append(f"Need at least two historical prices; found {len(historical)}. Synthetic observations are not reported as historical performance.")
            latest = history[-1] if history else None
            if latest is None:
                explanations.append("No eligible market observations were available as of the decision timestamp.")
            elif as_of - latest.observed_at > self.stale_after:
                regime = "stale_data" if regime != "insufficient_data" else regime
                explanations.append(f"Latest observation is older than stale threshold {self.stale_after}.")
            return_series[iid] = rets
            analyses.append(InstrumentMarketAnalysis(iid, len(history), len(rets), latest.observed_at if latest else None,
                latest.available_at if latest else None, cumulative, volatility, regime, tuple(explanations), kinds, lineage(tuple(history))))
        correlations: dict[tuple[str, str], Decimal] = {}
        coverage: dict[tuple[str, str], int] = {}
        for index, left in enumerate(instrument_ids):
            for right in instrument_ids[index + 1:]:
                common = sorted(set(return_series.get(left, {})) & set(return_series.get(right, {})))
                coverage[(left, right)] = len(common)
                if len(common) < self.minimum_returns:
                    continue
                xs = [return_series[left][date] for date in common]
                ys = [return_series[right][date] for date in common]
                mx = sum(xs, Decimal(0)) / len(xs)
                my = sum(ys, Decimal(0)) / len(ys)
                cov = sum(((x - mx) * (y - my) for x, y in zip(xs, ys)), Decimal(0))
                sx = sum(((x - mx) ** 2 for x in xs), Decimal(0))
                sy = sum(((y - my) ** 2 for y in ys), Decimal(0))
                if sx > 0 and sy > 0:
                    with localcontext() as ctx:
                        ctx.prec = 36
                        correlations[(left, right)] = cov / (sx * sy).sqrt()
        used_synthetic = any(ObservationKind.SYNTHETIC.value in item.data_kinds for item in analyses)
        note = "Synthetic data present; no synthetic observation is presented as actual Indian market performance." if used_synthetic else "Historical descriptive statistics use only historical observations available as of the query timestamp."
        return MarketAnalysis(as_of, tuple(analyses), correlations, coverage, note, used_synthetic)

    @staticmethod
    def _regime(cumulative: Decimal | None, volatility: Decimal | None) -> str:
        if cumulative is None or volatility is None:
            return "insufficient_data"
        if cumulative <= Decimal("-0.10"):
            return "downtrend"
        if cumulative >= Decimal("0.10"):
            return "uptrend"
        return "high_volatility_range" if volatility >= Decimal("0.25") else "range_bound"
