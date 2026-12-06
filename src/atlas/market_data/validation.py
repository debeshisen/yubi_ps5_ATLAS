"""Market-data validation without silently repairing or fabricating observations."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Mapping, Sequence

from atlas.market_data.models import MarketObservation, QualityFlag, expected_currency_unit
from atlas.models import Instrument


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    instrument_id: str | None = None
    observed_at: datetime | None = None


@dataclass(frozen=True)
class ValidationReport:
    issues: tuple[ValidationIssue, ...]
    missing_sessions: tuple[tuple[str, datetime], ...]

    @property
    def valid(self) -> bool:
        return not self.issues and not self.missing_sessions


def validate_observations(
    observations: Iterable[MarketObservation],
    instruments: Mapping[str, Instrument],
    *,
    expected_sessions: Sequence[datetime] = (),
    as_of: datetime | None = None,
    max_age: timedelta | None = None,
) -> ValidationReport:
    items = tuple(observations)
    issues: list[ValidationIssue] = []
    seen: set[tuple[str, datetime, str]] = set()
    found: set[tuple[str, datetime]] = set()
    if as_of is not None and (as_of.tzinfo is None or as_of.utcoffset() is None):
        raise ValueError("as_of must be timezone-aware")
    if max_age is not None and max_age.total_seconds() < 0:
        raise ValueError("max_age must be non-negative")
    for observation in items:
        key = (observation.instrument_id, observation.observed_at, observation.unit)
        if key in seen:
            issues.append(ValidationIssue("DUPLICATE", "duplicate instrument/time/unit observation", observation.instrument_id, observation.observed_at))
        seen.add(key)
        found.add((observation.instrument_id, observation.observed_at))
        if observation.value is None:  # defensive for deserializers bypassing dataclass checks
            issues.append(ValidationIssue("MISSING_VALUE", "observation value is missing", observation.instrument_id, observation.observed_at))
        if observation.value <= 0:
            issues.append(ValidationIssue("INVALID_PRICE", "price or observed value must be positive", observation.instrument_id, observation.observed_at))
        instrument = instruments.get(observation.instrument_id)
        if instrument is None:
            issues.append(ValidationIssue("UNKNOWN_INSTRUMENT", "instrument ID is not configured", observation.instrument_id, observation.observed_at))
        else:
            currency, unit = expected_currency_unit(instrument)
            if (observation.currency, observation.unit) != (currency, unit):
                issues.append(ValidationIssue("CURRENCY_UNIT_MISMATCH", f"expected {currency}/{unit}, got {observation.currency}/{observation.unit}", observation.instrument_id, observation.observed_at))
        if observation.available_at is not None and observation.available_at < observation.observed_at:
            issues.append(ValidationIssue("INVALID_AVAILABILITY", "availability precedes observation time", observation.instrument_id, observation.observed_at))
        if as_of is not None:
            if observation.observed_at > as_of:
                issues.append(ValidationIssue("FUTURE_OBSERVATION", "observation occurs after as_of", observation.instrument_id, observation.observed_at))
            if observation.available_at is not None and observation.available_at > as_of:
                issues.append(ValidationIssue("FUTURE_AVAILABILITY", "observation was not yet available at as_of", observation.instrument_id, observation.observed_at))
            if max_age is not None and as_of - observation.observed_at > max_age:
                issues.append(ValidationIssue("STALE", f"observation older than max_age {max_age}", observation.instrument_id, observation.observed_at))
        if QualityFlag.MISSING in observation.quality_flags:
            issues.append(ValidationIssue("MISSING_VALUE", "observation is flagged missing", observation.instrument_id, observation.observed_at))
        if QualityFlag.STALE in observation.quality_flags:
            issues.append(ValidationIssue("STALE", "observation is flagged stale", observation.instrument_id, observation.observed_at))
    missing = tuple(
        (instrument_id, session)
        for instrument_id in instruments
        for session in expected_sessions
        if (instrument_id, session) not in found
    )
    return ValidationReport(tuple(issues), missing)

