"""Portfolio diagnostics based only on marked positions and available historical returns."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Mapping

from atlas.agents.common import DataLineage, asset_bucket, instrument_values, lineage
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import ClientMandate, Instrument, PortfolioSnapshot


@dataclass(frozen=True)
class RiskAssessment:
    client_id: str
    portfolio_version: int
    as_of: object
    portfolio_value_rupees: Decimal | None
    allocation_weights: Mapping[str, Decimal]
    instrument_weights: Mapping[str, Decimal]
    volatility: Decimal | None
    volatility_status: str
    concentration: Decimal | None
    concentration_status: str
    liquidity_status: str
    unpriced_instruments: tuple[str, ...]
    observations: tuple[str, ...]
    data_provenance: tuple[DataLineage, ...]
    used_synthetic_data: bool


class RiskMonitoringAgent:
    def assess(self, mandate: ClientMandate, portfolio: PortfolioSnapshot, instruments: Mapping[str, Instrument], rows: tuple[MarketObservation, ...], *, as_of) -> RiskAssessment:
        if portfolio.client_id != mandate.client_id:
            raise ValueError("portfolio and mandate client IDs do not match")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        eligible = tuple(row for row in rows if row.observed_at <= as_of and row.available_at is not None and row.available_at <= as_of)
        if len(eligible) != len(rows):
            raise ValueError("risk monitor received observations not available as of query time")
        values, total, unpriced = instrument_values(portfolio, instruments, eligible)
        cash = Decimal(portfolio.cash_paise) / Decimal(100)
        complete = not unpriced and total > 0
        weights = {iid: value / total for iid, value in values.items()} if complete else {}
        if complete:
            weights["CASH"] = cash / total
            buckets = {key: Decimal(0) for key in ("equity", "fixed_income", "alternatives", "cash", "other")}
            for iid, weight in weights.items():
                buckets["cash" if iid == "CASH" else asset_bucket(instruments[iid])] += weight
        else:
            buckets = {}
        historical = [row for row in eligible if row.kind is ObservationKind.HISTORICAL and QualityFlag.MISSING not in row.quality_flags and QualityFlag.STALE not in row.quality_flags and QualityFlag.INVALID not in row.quality_flags]
        returns: dict[str, list[Decimal]] = {}
        for iid in {row.instrument_id for row in historical}:
            prices = sorted((row.observed_at, Decimal(row.value)) for row in historical if row.instrument_id == iid)
            returns[iid] = [current / previous - Decimal(1) for (_, previous), (_, current) in zip(prices, prices[1:]) if previous > 0]
        volatility = None
        vol_status = "unavailable: incomplete valuation or insufficient historical returns"
        if complete and values and all(len(returns.get(iid, [])) >= 2 for iid in values):
            series = [returns.get(iid, []) for iid in values]
            if series and len({len(item) for item in series}) == 1:
                portfolio_returns = [sum((weights[iid] * returns[iid][index] for iid in values), Decimal(0)) for index in range(len(series[0]))]
                if len(portfolio_returns) >= 2:
                    mean = sum(portfolio_returns, Decimal(0)) / len(portfolio_returns)
                    variance = sum(((item - mean) ** 2 for item in portfolio_returns), Decimal(0)) / (len(portfolio_returns) - 1)
                    with localcontext() as ctx:
                        ctx.prec = 36
                        volatility = (variance * Decimal(252)).sqrt()
                    vol_status = f"calculated from {len(portfolio_returns)} historical portfolio returns"
        concentration = max((value / total for value in values.values()), default=Decimal(0)) if complete else None
        concentration_status = "calculated" if concentration is not None else "unavailable: at least one held instrument lacks a current price"
        if not complete:
            liquidity_status = f"unknown: unpriced holdings {', '.join(unpriced)} prevent complete valuation"
        elif cash >= Decimal(mandate.minimum_liquidity_paise) / 100:
            liquidity_status = "cash meets mandate minimum; instrument liquidity classification is metadata only"
        else:
            liquidity_status = "cash below mandate minimum; liquidity concern"
        notes = []
        if any(row.kind is ObservationKind.SYNTHETIC for row in eligible):
            notes.append("Synthetic market observations are present; risk estimates are scenario diagnostics, not actual Indian-market performance.")
        if unpriced:
            notes.append("No price was available for every holding; total value, weights and concentration are incomplete.")
        if volatility is None:
            notes.append(vol_status)
        return RiskAssessment(mandate.client_id, portfolio.version, as_of, total if complete else None, buckets,
                              weights, volatility, vol_status, concentration, concentration_status,
                              liquidity_status, unpriced, tuple(notes), lineage(eligible),
                              any(row.kind is ObservationKind.SYNTHETIC for row in eligible))
