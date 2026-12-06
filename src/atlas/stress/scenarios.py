"""Configurable deterministic stress transformations for synthetic OHLC bars.

All prices remain integer paise. Scenarios describe controlled synthetic
fixtures; they are not historical reconstructions or market forecasts.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable, Mapping

import yaml

from atlas.market_data.bars import OHLCBar
from atlas.market_data.models import ObservationKind, QualityFlag

_TYPES = {
    "crash_recovery", "volatility_gap", "prolonged_bear", "illiquidity",
    "sector_decline", "halt", "missing", "stale", "inconsistent",
}


@dataclass(frozen=True)
class StressScenario:
    scenario_id: str
    scenario_type: str
    seed: int
    start_session: date | None = None
    end_session: date | None = None
    instrument_ids: tuple[str, ...] = ()
    sector: str | None = None
    shock_bps: int = 0
    recovery_bps: int = 0
    gap_bps: int = 0
    volatility_bps: int = 0
    zero_volume: bool = False
    description: str = "synthetic stress fixture"

    def __post_init__(self):
        if not self.scenario_id.strip():
            raise ValueError("scenario_id must be non-empty")
        if self.scenario_type not in _TYPES:
            raise ValueError(f"unsupported stress scenario type: {self.scenario_type}")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or self.seed < 0:
            raise ValueError("seed must be a non-negative integer")
        if self.start_session is not None and not isinstance(self.start_session, date):
            raise TypeError("start_session must be a date or None")
        if self.end_session is not None and not isinstance(self.end_session, date):
            raise TypeError("end_session must be a date or None")
        if self.start_session and self.end_session and self.start_session > self.end_session:
            raise ValueError("scenario start_session cannot follow end_session")
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in
               (self.shock_bps, self.recovery_bps, self.gap_bps, self.volatility_bps)):
            raise ValueError("scenario basis-point values must be non-negative integers")
        if not self.description.strip():
            raise ValueError("description must be non-empty")


@dataclass(frozen=True)
class BarFault:
    """Explicit data-quality fault for negative-path tests; never an OHLCBar."""

    scenario_id: str
    instrument_id: str
    session_date: date
    fault_type: str
    reason: str
    synthetic: bool = True


def load_scenarios(path: str | Path) -> tuple[StressScenario, ...]:
    """Load a small versioned YAML stress plan and validate every field."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("scenarios"), list):
        raise ValueError("stress configuration requires version: 1 and a scenarios list")
    scenarios = []
    for item in raw["scenarios"]:
        if not isinstance(item, dict):
            raise ValueError("each stress scenario must be a mapping")
        values = dict(item)
        for name in ("start_session", "end_session"):
            if values.get(name) is not None:
                if isinstance(values[name], date):
                    continue
                if not isinstance(values[name], str):
                    raise ValueError(f"{name} must be an ISO date string")
                values[name] = date.fromisoformat(values[name])
        values["instrument_ids"] = tuple(values.get("instrument_ids", ()))
        scenarios.append(StressScenario(**values))
    ids = [row.scenario_id for row in scenarios]
    if len(set(ids)) != len(ids):
        raise ValueError("stress scenario IDs must be unique")
    return tuple(scenarios)


def _scaled(price: int, factor: Decimal) -> int:
    value = (Decimal(price) * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(1, int(value))


def apply_scenarios(
    bars: Iterable[OHLCBar],
    scenarios: Iterable[StressScenario],
    *,
    sectors: Mapping[str, str] | None = None,
) -> tuple[tuple[OHLCBar, ...], tuple[BarFault, ...]]:
    """Apply ordered, reproducible shocks to synthetic bars only.

    Missing, stale, halt and inconsistent records are returned as explicit
    faults rather than silently rewritten into valid bars. A trading halt is
    represented as an unavailable execution price by omitting that bar.
    """
    source_bars = tuple(bars)
    plan = tuple(scenarios)
    if any(not isinstance(row, OHLCBar) for row in source_bars):
        raise TypeError("scenarios accept OHLCBar values only")
    if any(row.kind is not ObservationKind.SYNTHETIC for row in source_bars):
        raise ValueError("stress transformations require clearly labelled synthetic OHLC bars")
    if any(not isinstance(row, StressScenario) for row in plan):
        raise TypeError("scenarios must be StressScenario values")
    if len({row.scenario_id for row in plan}) != len(plan):
        raise ValueError("stress scenario IDs must be unique")
    sector_map = dict(sectors or {})
    result = list(source_bars)
    faults: list[BarFault] = []
    original_keys = {(bar.instrument_id, bar.session_date): bar for bar in source_bars}
    # Stable plan ordering means input mapping/iteration order cannot perturb output.
    for scenario in sorted(plan, key=lambda row: row.scenario_id):
        # Emit missing/stale/inconsistent/halt faults from the original target
        # grid so one earlier omission cannot erase later declared faults.
        for bar in source_bars:
            in_range = ((scenario.start_session is None or bar.session_date >= scenario.start_session)
                        and (scenario.end_session is None or bar.session_date <= scenario.end_session))
            selected = not scenario.instrument_ids or bar.instrument_id in scenario.instrument_ids
            if scenario.sector:
                selected = selected and sector_map.get(bar.instrument_id) == scenario.sector
            if in_range and selected and scenario.scenario_type in {"missing", "stale", "inconsistent", "halt"}:
                reason = ("synthetic trading halt: execution price unavailable" if scenario.scenario_type == "halt"
                          else scenario.description)
                faults.append(BarFault(scenario.scenario_id, bar.instrument_id, bar.session_date,
                    scenario.scenario_type, reason))
        output = []
        for bar in result:
            in_range = ((scenario.start_session is None or bar.session_date >= scenario.start_session)
                        and (scenario.end_session is None or bar.session_date <= scenario.end_session))
            selected = (not scenario.instrument_ids or bar.instrument_id in scenario.instrument_ids)
            if scenario.sector:
                selected = selected and sector_map.get(bar.instrument_id) == scenario.sector
            if not in_range or not selected:
                output.append(bar)
                continue
            provenance = dict(bar.provenance)
            # metadata encoding is a canonical semicolon list, not nested mutable state.
            labels = [item for item in provenance.get("stress_scenarios", "").split(",") if item]
            labels.append(scenario.scenario_id)
            provenance["stress_scenarios"] = ",".join(sorted(set(labels)))
            provenance["scenario_seed"] = str(scenario.seed)
            provenance["data_classification"] = "synthetic"
            if scenario.scenario_type in {"missing", "stale", "inconsistent"}:
                if scenario.scenario_type in {"missing", "inconsistent"}:
                    continue
                # Keep the observation but mark stale so strict consumers can reject it.
                output.append(replace(bar, provenance=provenance,
                    quality_flags=frozenset(set(bar.quality_flags) | {QualityFlag.STALE})))
                continue
            if scenario.scenario_type == "halt":
                continue
            factor = Decimal(1)
            if scenario.scenario_type == "crash_recovery":
                factor = Decimal(10_000 - scenario.shock_bps) / Decimal(10_000)
                if scenario.recovery_bps:
                    factor *= Decimal(10_000 + scenario.recovery_bps) / Decimal(10_000)
            elif scenario.scenario_type == "prolonged_bear":
                factor = Decimal(10_000 - scenario.shock_bps) / Decimal(10_000)
            elif scenario.scenario_type == "sector_decline":
                factor = Decimal(10_000 - scenario.shock_bps) / Decimal(10_000)
            elif scenario.scenario_type == "volatility_gap":
                # Seed determines direction; magnitude is bounded and reproducible.
                direction = -1 if scenario.seed % 2 == 0 else 1
                factor = Decimal(10_000 + direction * scenario.gap_bps) / Decimal(10_000)
            if factor <= 0:
                raise ValueError(f"scenario {scenario.scenario_id} creates a non-positive price factor")
            if factor != 1:
                opn, high, low, close = (_scaled(price, factor) for price in
                                         (bar.open_paise, bar.high_paise, bar.low_paise, bar.close_paise))
            else:
                opn, high, low, close = bar.open_paise, bar.high_paise, bar.low_paise, bar.close_paise
            if scenario.scenario_type == "volatility_gap" and scenario.volatility_bps:
                spread = max(1, _scaled(close, Decimal(scenario.volatility_bps) / Decimal(10_000)))
                high, low = close + spread, max(1, close - spread)
                opn = min(max(opn, low), high)
            if scenario.scenario_type == "illiquidity" and scenario.zero_volume:
                volume = trades = deliverable = 0
            else:
                volume, trades, deliverable = bar.volume, bar.trades, bar.deliverable_quantity
            output.append(replace(bar, open_paise=opn, high_paise=high, low_paise=low,
                close_paise=close, volume=volume, trades=trades, deliverable_quantity=deliverable,
                provenance=provenance))
        result = output
    return tuple(sorted(result, key=lambda row: (row.session_date, row.instrument_id))), tuple(faults)
