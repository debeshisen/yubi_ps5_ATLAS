"""YAML settings loader with explicit schema and range validation."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Settings:
    seed: int
    synthetic_client_count: int
    initial_investment_min_paise: int
    initial_investment_max_paise: int
    horizon_days: int
    rebalance_frequency_days: int
    risk_profiles: dict[str, dict[str, str]]
    instruments: tuple[dict[str, Any], ...]


def _integer(value: object, field: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def load_settings(path: str | Path) -> Settings:
    """Load and validate settings from YAML; errors name the failing field."""
    config_path = Path(path)
    try:
        with config_path.open("r", encoding="utf-8") as stream:
            raw = yaml.safe_load(stream)
    except OSError as exc:
        raise FileNotFoundError(f"cannot read ATLAS configuration {config_path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("configuration root must be a mapping")
    try:
        simulation, clients, profiles, instruments = (raw[k] for k in ("simulation", "clients", "risk_profiles", "instruments"))
    except KeyError as exc:
        raise ValueError(f"missing configuration section: {exc.args[0]}") from exc
    if not all(isinstance(x, dict) for x in (simulation, clients, profiles)) or not isinstance(instruments, list):
        raise ValueError("simulation, clients and risk_profiles must be mappings; instruments must be a list")
    seed = _integer(simulation.get("seed"), "simulation.seed", 0)
    count = _integer(clients.get("count"), "clients.count", 50)
    low = _integer(clients.get("initial_investment_min_paise"), "clients.initial_investment_min_paise")
    high = _integer(clients.get("initial_investment_max_paise"), "clients.initial_investment_max_paise")
    horizon = _integer(clients.get("horizon_days"), "clients.horizon_days")
    frequency = _integer(clients.get("rebalance_frequency_days"), "clients.rebalance_frequency_days")
    if high < low:
        raise ValueError("clients.initial_investment_max_paise must be >= minimum")
    expected = {"Conservative", "Moderate", "Aggressive"}
    if set(profiles) != expected:
        raise ValueError("risk_profiles must define Conservative, Moderate, and Aggressive")
    for name, settings in profiles.items():
        if not isinstance(settings, dict) or set(settings) != {"maximum_equity_exposure", "minimum_fixed_income_exposure", "maximum_asset_concentration", "maximum_turnover"}:
            raise ValueError(f"risk_profiles.{name} has invalid fields")
        for field, value in settings.items():
            try:
                from decimal import Decimal
                rate = Decimal(str(value))
            except Exception as exc:
                raise ValueError(f"risk_profiles.{name}.{field} must be a decimal ratio") from exc
            if not rate.is_finite() or not Decimal("0") <= rate <= Decimal("1"):
                raise ValueError(f"risk_profiles.{name}.{field} must be in [0, 1]")
    required_instrument_fields = {"instrument_id", "asset_class", "currency", "lot_size", "liquidity_class", "issuer", "sector", "provenance"}
    ids: set[str] = set()
    for index, inst in enumerate(instruments):
        if not isinstance(inst, dict) or set(inst) != required_instrument_fields:
            raise ValueError(f"instruments[{index}] has invalid fields")
        iid = inst["instrument_id"]
        if not isinstance(iid, str) or not iid.strip() or iid in ids:
            raise ValueError(f"instruments[{index}].instrument_id must be non-empty and unique")
        ids.add(iid)
        _integer(inst["lot_size"], f"instruments[{index}].lot_size")
        if inst["currency"] != "INR":
            raise ValueError(f"instruments[{index}].currency must be INR")
    if not instruments:
        raise ValueError("instruments must contain at least one entry")
    return Settings(seed, count, low, high, horizon, frequency, profiles, tuple(instruments))
