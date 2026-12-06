"""Shared pure helpers and provenance summaries for proposal agents."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Mapping

from atlas.market_data.models import MarketObservation
from atlas.models import Instrument, PortfolioSnapshot


@dataclass(frozen=True)
class DataLineage:
    instrument_id: str
    observed_at: datetime
    available_at: datetime
    source: str
    kind: str
    provenance: Mapping[str, str]
    quality_flags: tuple[str, ...]


def lineage(rows: tuple[MarketObservation, ...]) -> tuple[DataLineage, ...]:
    return tuple(DataLineage(row.instrument_id, row.observed_at, row.available_at, row.source,
                             row.kind.value, dict(row.provenance), tuple(sorted(flag.value for flag in row.quality_flags)))
                 for row in rows if row.available_at is not None)


def asset_bucket(instrument: Instrument) -> str:
    """Map configured Indian-market categories into mandate allocation buckets."""
    if instrument.asset_class in {"EQUITY", "MUTUAL_FUND"}:
        return "equity"
    if instrument.asset_class in {"GOVERNMENT_SECURITY", "TREASURY_BILL"}:
        return "fixed_income"
    if instrument.asset_class in {"REIT", "INVIT"}:
        return "alternatives"
    return "other"


def price_rupees(row: MarketObservation) -> Decimal:
    if row.currency == "INR" and row.unit == "paise_per_unit" and isinstance(row.value,int) and not isinstance(row.value,bool):
        return Decimal(row.value) / Decimal(100)
    if row.currency == "INR" and row.unit == "INR_per_unit" and isinstance(row.value,(int,Decimal)) and not isinstance(row.value,bool):
        return Decimal(row.value)
    raise ValueError(f"{row.instrument_id}: expected an INR per-unit price with an explicit supported unit")


def instrument_values(portfolio: PortfolioSnapshot, instruments: Mapping[str, Instrument], rows: tuple[MarketObservation, ...]) -> tuple[dict[str, Decimal], Decimal, tuple[str, ...]]:
    prices = {row.instrument_id: price_rupees(row) for row in rows}
    values: dict[str, Decimal] = {}
    unpriced = []
    for instrument_id, quantity in portfolio.positions.items():
        if instrument_id not in instruments:
            unpriced.append(instrument_id)
            continue
        if instrument_id not in prices:
            unpriced.append(instrument_id)
            continue
        values[instrument_id] = prices[instrument_id] * quantity
    total = Decimal(portfolio.cash_paise) / Decimal(100) + sum(values.values(), Decimal(0))
    return values, total, tuple(sorted(unpriced))
