"""Validated versioned compliance and educational cost assumptions."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import yaml


def _ratio(value: object, field: str) -> Decimal:
    if isinstance(value, float):
        raise TypeError(f"{field} must be a decimal string, not float")
    try:
        result = Decimal(value)
    except Exception as exc:
        raise ValueError(f"{field} must be a decimal ratio") from exc
    if not result.is_finite() or result < 0 or result > 1:
        raise ValueError(f"{field} must be in [0, 1]")
    return result


@dataclass(frozen=True)
class CostModel:
    version: str
    transaction_cost_bps: Decimal
    slippage_bps: Decimal
    minimum_cost_paise: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("cost model version is required")
        for name, value in (("transaction_cost_bps", self.transaction_cost_bps), ("slippage_bps", self.slippage_bps)):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a non-negative Decimal")
        if isinstance(self.minimum_cost_paise, bool) or not isinstance(self.minimum_cost_paise, int) or self.minimum_cost_paise < 0:
            raise ValueError("minimum_cost_paise must be a non-negative integer")


@dataclass(frozen=True)
class ComplianceRules:
    version: str
    maximum_issuer_concentration: Decimal
    maximum_sector_concentration: Decimal
    maximum_position_quantity: int
    permitted_liquidity_classes: frozenset[str]
    max_price_age_seconds: int
    require_availability_timestamp: bool
    allow_short_selling: bool
    remediation: str
    turnover_window_trading_sessions: int
    turnover_denominator: str
    cost_model: CostModel

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("ruleset version is required")
        _ratio(self.maximum_issuer_concentration, "maximum_issuer_concentration")
        _ratio(self.maximum_sector_concentration, "maximum_sector_concentration")
        for name, value in (("maximum_position_quantity", self.maximum_position_quantity), ("max_price_age_seconds", self.max_price_age_seconds), ("turnover_window_trading_sessions", self.turnover_window_trading_sessions)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not self.permitted_liquidity_classes or any(not value.strip() for value in self.permitted_liquidity_classes):
            raise ValueError("at least one permitted liquidity class is required")
        if self.remediation != "directional_non_worsening":
            raise ValueError("unsupported remediation policy")
        if self.turnover_denominator != "initial_investment_paise":
            raise ValueError("unsupported turnover denominator")


@dataclass(frozen=True)
class TurnoverEvent:
    trading_session: int
    gross_notional_paise: int

    def __post_init__(self) -> None:
        if isinstance(self.trading_session, bool) or not isinstance(self.trading_session, int) or self.trading_session < 0:
            raise ValueError("trading_session must be a non-negative integer index")
        if isinstance(self.gross_notional_paise, bool) or not isinstance(self.gross_notional_paise, int) or self.gross_notional_paise < 0:
            raise ValueError("gross_notional_paise must be a non-negative integer")


def load_compliance_rules(path: str | Path) -> ComplianceRules:
    config_path = Path(path)
    try:
        with config_path.open("r", encoding="utf-8") as stream:
            raw = yaml.safe_load(stream)
    except OSError as exc:
        raise FileNotFoundError(f"cannot read compliance rules {config_path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid compliance YAML: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != {"version", "limits", "turnover", "cost_model"}:
        raise ValueError("compliance rules must contain version, limits, turnover, and cost_model")
    limits, turnover, costs = raw["limits"], raw["turnover"], raw["cost_model"]
    if not all(isinstance(item, dict) for item in (limits, turnover, costs)):
        raise ValueError("limits, turnover and cost_model must be mappings")
    try:
        required_limits = {"maximum_issuer_concentration", "maximum_sector_concentration", "maximum_position_quantity", "permitted_liquidity_classes", "max_price_age_seconds", "require_availability_timestamp", "allow_short_selling", "remediation"}
        if set(limits) != required_limits or set(turnover) != {"window_trading_sessions", "denominator"} or set(costs) != {"version", "transaction_cost_bps", "slippage_bps", "minimum_cost_paise", "note"}:
            raise ValueError("invalid compliance rules fields")
        if not isinstance(limits["require_availability_timestamp"], bool) or not isinstance(limits["allow_short_selling"], bool):
            raise ValueError("availability and short-selling controls must be booleans")
        if not isinstance(limits["permitted_liquidity_classes"], list) or any(not isinstance(x, str) for x in limits["permitted_liquidity_classes"]):
            raise ValueError("permitted_liquidity_classes must be a string list")
        cost_model = CostModel(str(costs["version"]), Decimal(str(costs["transaction_cost_bps"])), Decimal(str(costs["slippage_bps"])), costs["minimum_cost_paise"], str(costs["note"]))
        return ComplianceRules(str(raw["version"]), _ratio(limits["maximum_issuer_concentration"], "maximum_issuer_concentration"),
            _ratio(limits["maximum_sector_concentration"], "maximum_sector_concentration"), limits["maximum_position_quantity"],
            frozenset(limits["permitted_liquidity_classes"]), limits["max_price_age_seconds"],
            limits["require_availability_timestamp"], limits["allow_short_selling"], str(limits["remediation"]),
            turnover["window_trading_sessions"], str(turnover["denominator"]), cost_model)
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith(("invalid compliance", "availability", "permitted_", "unsupported", "maximum_", "at least", "transaction_cost", "slippage", "minimum_", "turnover_", "cost model", "ruleset")):
            raise
        raise ValueError(f"invalid compliance rules: {exc}") from exc
