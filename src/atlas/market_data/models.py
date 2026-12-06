"""Market-data value contracts. Monetary prices are integer paise; other values use Decimal."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Mapping

from atlas.models import Instrument


class ObservationKind(str, Enum):
    HISTORICAL = "historical"
    SYNTHETIC = "synthetic"


class QualityFlag(str, Enum):
    VERIFIED = "verified"
    SYNTHETIC = "synthetic"
    MISSING = "missing"
    STALE = "stale"
    DUPLICATE = "duplicate"
    INVALID = "invalid"
    OUTLIER = "outlier"
    SOURCE_UNVERIFIED = "source_unverified"


@dataclass(frozen=True)
class MarketObservation:
    instrument_id: str
    observed_at: datetime
    available_at: datetime | None
    value: int | Decimal
    currency: str
    unit: str
    source: str
    kind: ObservationKind
    provenance: Mapping[str, str]
    quality_flags: frozenset[QualityFlag] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("instrument_id must be non-empty")
        for name, moment in (("observed_at", self.observed_at), ("available_at", self.available_at)):
            if moment is not None and (not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None):
                raise ValueError(f"{name} must be a timezone-aware datetime or None")
        if self.value is None:
            raise ValueError("market observation value is missing")
        if not isinstance(self.value, (int, Decimal)) or isinstance(self.value, bool):
            raise TypeError("value must be integer paise or Decimal; binary floats are forbidden")
        if isinstance(self.value, Decimal) and not self.value.is_finite():
            raise ValueError("value must be finite")
        if self.value <= 0:
            raise ValueError("market observation value must be positive")
        if not all(isinstance(v, str) and v.strip() for v in (self.currency, self.unit, self.source)):
            raise ValueError("currency, unit and source must be non-empty strings")
        if not isinstance(self.kind, ObservationKind):
            raise TypeError("kind must be ObservationKind")
        if not isinstance(self.provenance, Mapping) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in self.provenance.items()):
            raise TypeError("provenance must be a string-to-string mapping")
        if self.currency == "INR" and self.unit == "paise_per_unit" and not isinstance(self.value, int):
            raise TypeError("INR paise_per_unit values must be integer paise")
        if not isinstance(self.quality_flags, frozenset) or any(not isinstance(flag, QualityFlag) for flag in self.quality_flags):
            raise TypeError("quality_flags must be a frozenset of QualityFlag")


@dataclass(frozen=True)
class MarketSeries:
    observations: tuple[MarketObservation, ...]
    source: str
    kind: ObservationKind
    metadata: Mapping[str, str]

    def __post_init__(self) -> None:
        if any(item.source != self.source or item.kind is not self.kind for item in self.observations):
            raise ValueError("a MarketSeries must have one consistent source and observation kind")


def expected_currency_unit(instrument: Instrument) -> tuple[str, str]:
    """Return expected quote currency/unit for supported configured instrument categories."""
    if instrument.market_unit:
        return instrument.currency, instrument.market_unit
    if instrument.asset_class == "INDEX":
        return "INDEX", "index_points"
    if instrument.asset_class == "MACRO_SERIES":
        return instrument.currency, instrument.market_unit
    if instrument.currency == "INR" and instrument.asset_class in {
        "EQUITY", "GOVERNMENT_SECURITY", "TREASURY_BILL", "REIT", "INVIT"
    }:
        return "INR", "paise_per_unit"
    if instrument.currency == "INR" and instrument.asset_class == "MUTUAL_FUND":
        return "INR", "paise_per_unit"
    return instrument.currency, "units"
