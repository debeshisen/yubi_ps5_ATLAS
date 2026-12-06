"""Immutable point-in-time observation store."""

from datetime import datetime, timedelta
from typing import Iterable, Mapping, Sequence

from atlas.market_data.models import MarketObservation
from atlas.market_data.provider import MarketDataProvider
from atlas.market_data.validation import ValidationReport, validate_observations
from atlas.models import Instrument


class InMemoryMarketDataStore(MarketDataProvider):
    """In-memory provider which rejects future data and filters by availability time."""

    def __init__(self, observations: Iterable[MarketObservation], instruments: Mapping[str, Instrument]):
        self._observations = tuple(observations)
        self._instruments = dict(instruments)
        self._report = validate_observations(self._observations, self._instruments)
        unsafe = {"UNKNOWN_INSTRUMENT", "INVALID_AVAILABILITY", "CURRENCY_UNIT_MISMATCH", "INVALID_PRICE", "DUPLICATE"}
        found = [issue for issue in self._report.issues if issue.code in unsafe]
        if found:
            raise ValueError("invalid market data: " + "; ".join(f"{x.code}: {x.message}" for x in found))

    @property
    def validation_report(self) -> ValidationReport:
        return self._report

    def observations(self, instrument_ids: Sequence[str], *, as_of: datetime) -> tuple[MarketObservation, ...]:
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        ids = set(instrument_ids)
        unknown = ids - self._instruments.keys()
        if unknown:
            raise KeyError(f"unknown instrument IDs: {', '.join(sorted(unknown))}")
        visible = []
        for item in self._observations:
            if item.instrument_id not in ids:
                continue
            if item.observed_at > as_of:
                continue
            # Unknown availability is conservative: it is not eligible for PIT access.
            if item.available_at is None or item.available_at > as_of:
                continue
            visible.append(item)
        return tuple(sorted(visible, key=lambda item: (item.observed_at, item.instrument_id)))

    def latest(self, instrument_ids: Sequence[str], *, as_of: datetime, max_age: timedelta | None = None) -> tuple[MarketObservation, ...]:
        rows = self.observations(instrument_ids, as_of=as_of)
        latest_by_id: dict[str, MarketObservation] = {}
        for row in rows:
            if max_age is not None and as_of - row.observed_at > max_age:
                continue
            latest_by_id[row.instrument_id] = row
        return tuple(latest_by_id[key] for key in sorted(latest_by_id))
