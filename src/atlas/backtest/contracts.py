"""Immutable run/config/result contracts for the Phase 7B historical runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
import re
from types import MappingProxyType
from typing import Literal, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from atlas.models import ClientMandate

BacktestStatus = Literal["NOT_RUN", "BLOCKED", "INCOMPLETE", "COMPLETED", "FAILED"]
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")


def _date(value: date, name: str) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{name} must be a date")


def _nonempty(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty")


@dataclass(frozen=True)
class BacktestConfig:
    """Versioned inputs and explicit sessions for a deterministic historical run."""

    start_session: date
    end_session: date
    universe: tuple[str, ...]
    calendar_sessions: tuple[date, ...]
    rebalance_every_sessions: int = 21
    decision_time: time = time(16, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    exchange_timezone: str = "Asia/Kolkata"
    availability_assumption_version: str = "nse-eod-next-session-0915-ist-v1"
    cost_model_version: str = "educational-cost-v1"
    data_hashes: Mapping[str, str] = field(default_factory=dict)
    seed: int | None = None
    max_mark_age: timedelta = timedelta(days=7)

    def __post_init__(self) -> None:
        _date(self.start_session, "start_session")
        _date(self.end_session, "end_session")
        if self.start_session > self.end_session:
            raise ValueError("start_session cannot be after end_session")
        if not isinstance(self.universe, tuple) or not self.universe or any(not isinstance(i, str) or not i.strip() for i in self.universe):
            raise ValueError("universe must be a non-empty tuple of instrument IDs")
        if len(set(self.universe)) != len(self.universe):
            raise ValueError("universe instrument IDs must be unique")
        if not isinstance(self.calendar_sessions, tuple) or not self.calendar_sessions:
            raise ValueError("calendar_sessions must be a non-empty tuple of explicit sessions")
        for session in self.calendar_sessions:
            _date(session, "calendar session")
        if tuple(sorted(set(self.calendar_sessions))) != self.calendar_sessions:
            raise ValueError("calendar_sessions must be strictly increasing and unique")
        if self.start_session not in self.calendar_sessions or self.end_session not in self.calendar_sessions:
            raise ValueError("start and end sessions must belong to the supplied calendar")
        if isinstance(self.rebalance_every_sessions, bool) or not isinstance(self.rebalance_every_sessions, int) or self.rebalance_every_sessions <= 0:
            raise ValueError("rebalance_every_sessions must be a positive integer")
        if not isinstance(self.decision_time, time) or self.decision_time.tzinfo is None:
            raise ValueError("decision_time must be a timezone-aware time")
        _nonempty(self.exchange_timezone, "exchange_timezone")
        try:
            ZoneInfo(self.exchange_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown exchange timezone: {self.exchange_timezone}") from exc
        _nonempty(self.availability_assumption_version, "availability_assumption_version")
        _nonempty(self.cost_model_version, "cost_model_version")
        if self.seed is not None and (isinstance(self.seed, bool) or not isinstance(self.seed, int) or self.seed < 0):
            raise ValueError("seed must be a non-negative integer or None")
        if not isinstance(self.max_mark_age, timedelta) or self.max_mark_age.total_seconds() < 0:
            raise ValueError("max_mark_age must be a non-negative timedelta")
        if not isinstance(self.data_hashes, Mapping) or any(
            not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not _SHA256.fullmatch(value)
            for key, value in self.data_hashes.items()
        ):
            raise ValueError("data_hashes must map non-empty source keys to SHA-256 hex digests")
        object.__setattr__(self, "universe", tuple(self.universe))
        object.__setattr__(self, "calendar_sessions", tuple(self.calendar_sessions))
        object.__setattr__(self, "data_hashes", MappingProxyType(dict(self.data_hashes)))


@dataclass(frozen=True)
class BacktestRun:
    """A mandate and pinned config identifying one requested, isolated run."""

    run_id: str
    mandate: ClientMandate
    config: BacktestConfig

    def __post_init__(self) -> None:
        _nonempty(self.run_id, "run_id")
        if not isinstance(self.mandate, ClientMandate):
            raise TypeError("mandate must be ClientMandate")
        if not isinstance(self.config, BacktestConfig):
            raise TypeError("config must be BacktestConfig")


@dataclass(frozen=True)
class BacktestResult:
    """Typed run outcome, including explicit incomplete/interrupted status."""

    run_id: str
    status: BacktestStatus = "NOT_RUN"
    sessions_evaluated: int = 0
    metrics: Mapping[str, float | None] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    artifact_hashes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _nonempty(self.run_id, "run_id")
        if self.status not in {"NOT_RUN", "BLOCKED", "INCOMPLETE", "COMPLETED", "FAILED"}:
            raise ValueError("unsupported backtest status")
        if isinstance(self.sessions_evaluated, bool) or not isinstance(self.sessions_evaluated, int) or self.sessions_evaluated < 0:
            raise ValueError("sessions_evaluated must be a non-negative integer")
        if not isinstance(self.metrics, Mapping) or any(
            not isinstance(name, str) or not name.strip() or
            (value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)))
            for name, value in self.metrics.items()
        ):
            raise ValueError("metrics must map names to finite numeric values or None")
        if not isinstance(self.limitations, tuple) or any(not isinstance(item, str) or not item.strip() for item in self.limitations):
            raise ValueError("limitations must be a tuple of non-empty strings")
        if not isinstance(self.artifact_hashes, Mapping) or any(
            not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not _SHA256.fullmatch(value)
            for key, value in self.artifact_hashes.items()
        ):
            raise ValueError("artifact_hashes must map names to SHA-256 hex digests")
        object.__setattr__(self, "metrics", MappingProxyType(dict(self.metrics)))
        object.__setattr__(self, "artifact_hashes", MappingProxyType(dict(self.artifact_hashes)))
