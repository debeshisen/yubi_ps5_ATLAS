"""Immutable OHLC bars and read-only point-in-time bar access.

This contract sits alongside scalar MarketObservation. It performs no file
loading, calendar inference, adjustment, filling, or simulation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from types import MappingProxyType
from typing import Iterable, Mapping, Protocol, Sequence
import re
from zoneinfo import ZoneInfo

from atlas.market_data.models import (
    MarketObservation,
    ObservationKind,
    QualityFlag,
    expected_currency_unit,
)
from atlas.market_data.validation import ValidationIssue, ValidationReport, validate_observations
from atlas.models import Instrument

_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
IST = ZoneInfo("Asia/Kolkata")


def _aware(value: datetime | None, name: str, *, allow_none: bool = False) -> None:
    if value is None and allow_none:
        return
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware" + (" or None" if allow_none else ""))


def _integer(value: int, name: str, *, positive: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < (1 if positive else 0):
        raise ValueError(f"{name} must be {'positive' if positive else 'non-negative'}")


@dataclass(frozen=True)
class OHLCBar:
    """One instrument's unadjusted exchange-session OHLCV record.

    Prices are integer paise per share/unit; all quantities are whole units.
    `available_at=None` means the bar is retained but never PIT-visible.
    """

    instrument_id: str
    session_date: date
    open_paise: int
    high_paise: int
    low_paise: int
    close_paise: int
    volume: int
    trades: int
    deliverable_quantity: int
    observed_at: datetime
    available_at: datetime | None
    currency: str
    unit: str
    source: str
    provenance: Mapping[str, str]
    raw_file_sha256: str
    quality_flags: frozenset[QualityFlag] = frozenset()
    kind: ObservationKind = ObservationKind.HISTORICAL

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("instrument_id must be non-empty")
        if not isinstance(self.session_date, date) or isinstance(self.session_date, datetime):
            raise TypeError("session_date must be a date, not a datetime")
        _aware(self.observed_at, "observed_at")
        _aware(self.available_at, "available_at", allow_none=True)
        if self.available_at is not None and self.available_at < self.observed_at:
            raise ValueError("available_at cannot precede observed_at")
        for name in ("open_paise", "high_paise", "low_paise", "close_paise"):
            _integer(getattr(self, name), name, positive=True)
        if not (self.low_paise <= self.open_paise <= self.high_paise):
            raise ValueError("open_paise must be between low_paise and high_paise")
        if not (self.low_paise <= self.close_paise <= self.high_paise):
            raise ValueError("close_paise must be between low_paise and high_paise")
        for name in ("volume", "trades", "deliverable_quantity"):
            _integer(getattr(self, name), name)
        if self.deliverable_quantity > self.volume:
            raise ValueError("deliverable_quantity cannot exceed volume")
        for name in ("currency", "unit", "source"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be non-empty")
        if not isinstance(self.provenance, Mapping) or any(
            not isinstance(key, str) or not key.strip() or not isinstance(value, str)
            for key, value in self.provenance.items()
        ):
            raise TypeError("provenance must be a string-to-string mapping")
        if not isinstance(self.raw_file_sha256, str) or not _SHA256.fullmatch(self.raw_file_sha256):
            raise ValueError("raw_file_sha256 must be a 64-character SHA-256 hex digest")
        if not isinstance(self.quality_flags, frozenset) or any(
            not isinstance(flag, QualityFlag) for flag in self.quality_flags
        ):
            raise TypeError("quality_flags must be a frozenset of QualityFlag")
        if not isinstance(self.kind, ObservationKind):
            raise TypeError("kind must be ObservationKind")
        object.__setattr__(self, "provenance", MappingProxyType(dict(self.provenance)))

    def to_observation(self) -> MarketObservation:
        """Adapt this validated bar's close to the existing scalar agent contract."""
        provenance = dict(self.provenance)
        provenance.update({
            "session_date": self.session_date.isoformat(),
            "open_paise": str(self.open_paise),
            "high_paise": str(self.high_paise),
            "low_paise": str(self.low_paise),
            "volume": str(self.volume),
            "trades": str(self.trades),
            "deliverable_quantity": str(self.deliverable_quantity),
            "raw_file_sha256": self.raw_file_sha256,
        })
        return MarketObservation(
            instrument_id=self.instrument_id,
            observed_at=self.observed_at,
            available_at=self.available_at,
            value=self.close_paise,
            currency=self.currency,
            unit=self.unit,
            source=self.source,
            kind=self.kind,
            provenance=provenance,
            quality_flags=self.quality_flags,
        )


class MarketBarProvider(Protocol):
    """Return only explicit OHLC bars known by the requested point in time."""

    def bars(
        self,
        instrument_ids: Sequence[str],
        *,
        as_of: datetime,
        start_session: date | None = None,
        end_session: date | None = None,
    ) -> tuple[OHLCBar, ...]: ...


def validate_market_bars(
    bars: Iterable[OHLCBar],
    instruments: Mapping[str, Instrument],
    calendar_sessions: Mapping[str, Iterable[date]],
    *,
    exchange_timezone: tzinfo = IST,
) -> ValidationReport:
    """Validate identity, units, explicit exchange sessions and uniqueness."""
    items = tuple(bars)
    issues: list[ValidationIssue] = []
    seen_sessions: set[tuple[str, date]] = set()
    for bar in items:
        if not isinstance(bar, OHLCBar):
            issues.append(ValidationIssue("INVALID_BAR", "item is not an OHLCBar"))
            continue
        identity = (bar.instrument_id, bar.session_date)
        if identity in seen_sessions:
            issues.append(ValidationIssue(
                "DUPLICATE_SESSION", "duplicate instrument/session bar", bar.instrument_id, bar.observed_at
            ))
        seen_sessions.add(identity)
        instrument = instruments.get(bar.instrument_id)
        if instrument is None:
            issues.append(ValidationIssue(
                "UNKNOWN_INSTRUMENT", "instrument ID is not configured", bar.instrument_id, bar.observed_at
            ))
        else:
            expected = expected_currency_unit(instrument)
            if (bar.currency, bar.unit) != expected:
                issues.append(ValidationIssue(
                    "CURRENCY_UNIT_MISMATCH", f"expected {expected[0]}/{expected[1]}, got {bar.currency}/{bar.unit}",
                    bar.instrument_id, bar.observed_at,
                ))
        expected_sessions = calendar_sessions.get(bar.instrument_id)
        if expected_sessions is None:
            issues.append(ValidationIssue(
                "MISSING_CALENDAR", "no explicit exchange calendar supplied for instrument", bar.instrument_id,
                bar.observed_at,
            ))
        elif bar.session_date not in expected_sessions:
            issues.append(ValidationIssue(
                "CALENDAR_MISMATCH", "session is absent from the supplied exchange calendar", bar.instrument_id,
                bar.observed_at,
            ))
        if bar.observed_at.astimezone(exchange_timezone).date() != bar.session_date:
            issues.append(ValidationIssue(
                "SESSION_TIMESTAMP_MISMATCH", "observed_at does not fall on the declared session in exchange timezone",
                bar.instrument_id, bar.observed_at,
            ))
    # Reuse scalar validation for the shared instrument/unit, timestamp,
    # duplicate-instant and quality conventions instead of maintaining a second copy.
    scalar_rows = tuple(bar.to_observation() for bar in items if isinstance(bar, OHLCBar))
    scalar_report = validate_observations(scalar_rows, instruments)
    issues.extend(scalar_report.issues)
    return ValidationReport(tuple(issues), ())


class InMemoryMarketBarProvider:
    """Immutable, deterministic bar provider using caller-supplied calendars."""

    def __init__(
        self,
        bars: Iterable[OHLCBar],
        instruments: Mapping[str, Instrument],
        calendar_sessions: Mapping[str, Iterable[date]],
        *,
        exchange_timezone: tzinfo = IST,
    ) -> None:
        if not isinstance(exchange_timezone, tzinfo):
            raise TypeError("exchange_timezone must be a tzinfo")
        self._instruments = dict(instruments)
        self._calendars = {}
        for instrument_id, sessions in calendar_sessions.items():
            normalized = tuple(sessions)
            if any(not isinstance(session, date) or isinstance(session, datetime) for session in normalized):
                raise TypeError(f"calendar sessions for {instrument_id} must be date values")
            self._calendars[instrument_id] = frozenset(normalized)
        self._exchange_timezone = exchange_timezone
        self._bars = tuple(bars)
        report = validate_market_bars(
            self._bars, self._instruments, self._calendars, exchange_timezone=exchange_timezone
        )
        if not report.valid:
            details = "; ".join(f"{issue.code}: {issue.message}" for issue in report.issues)
            raise ValueError("invalid market bars: " + details)
        self._bars = tuple(sorted(self._bars, key=lambda bar: (bar.session_date, bar.instrument_id)))

    @property
    def instruments(self) -> Mapping[str, Instrument]:
        return dict(self._instruments)

    @property
    def calendar_sessions(self) -> Mapping[str, frozenset[date]]:
        return dict(self._calendars)

    def bars(
        self,
        instrument_ids: Sequence[str],
        *,
        as_of: datetime,
        start_session: date | None = None,
        end_session: date | None = None,
    ) -> tuple[OHLCBar, ...]:
        _aware(as_of, "as_of")
        for name, value in (("start_session", start_session), ("end_session", end_session)):
            if value is not None and (not isinstance(value, date) or isinstance(value, datetime)):
                raise TypeError(f"{name} must be a date or None")
        if start_session is not None and end_session is not None and start_session > end_session:
            raise ValueError("start_session cannot be after end_session")
        requested = set(instrument_ids)
        unknown = requested - self._instruments.keys()
        if unknown:
            raise KeyError(f"unknown market-bar instrument IDs: {', '.join(sorted(unknown))}")
        local_as_of_date = as_of.astimezone(self._exchange_timezone).date()
        visible = (
            bar for bar in self._bars
            if bar.instrument_id in requested
            and bar.session_date <= local_as_of_date
            and (start_session is None or bar.session_date >= start_session)
            and (end_session is None or bar.session_date <= end_session)
            and bar.observed_at <= as_of
            and bar.available_at is not None
            and bar.available_at <= as_of
        )
        return tuple(visible)

    def observations(
        self,
        instrument_ids: Sequence[str],
        *,
        as_of: datetime,
    ) -> tuple[MarketObservation, ...]:
        """Expose eligible closes through the unchanged Phase 2 provider shape."""
        return tuple(bar.to_observation() for bar in self.bars(instrument_ids, as_of=as_of))

