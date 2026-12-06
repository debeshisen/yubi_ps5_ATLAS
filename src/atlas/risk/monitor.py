"""Versioned configurable risk thresholds and deduplicated read-only alerts."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from typing import Mapping

from atlas.risk.analytics import RiskReport


@dataclass(frozen=True)
class RiskRule:
    rule_id: str
    metric: str
    threshold: float
    direction: str = "max"
    severity: str = "WARNING"

    def __post_init__(self):
        if not isinstance(self.rule_id,str) or not self.rule_id.strip() or not isinstance(self.metric,str) or not self.metric.strip() or self.direction not in {"max", "min"}:
            raise ValueError("risk rule requires ID, metric, and max/min direction")
        if self.severity not in {"INFO", "WARNING", "HIGH", "CRITICAL"}:
            raise ValueError("unsupported risk alert severity")
        if isinstance(self.threshold,bool) or not isinstance(self.threshold,(int,float)) or not isfinite(self.threshold):
            raise ValueError("risk threshold must be a finite number")


@dataclass(frozen=True)
class RiskRules:
    version: str
    rules: tuple[RiskRule, ...]
    cooldown_seconds: int = 86400

    def __post_init__(self):
        object.__setattr__(self,"rules",tuple(self.rules))
        if not self.version.strip() or isinstance(self.cooldown_seconds,bool) or not isinstance(self.cooldown_seconds,int) or self.cooldown_seconds < 0:
            raise ValueError("risk rules version and non-negative cooldown are required")
        if any(not isinstance(rule,RiskRule) for rule in self.rules):
            raise TypeError("rules must contain RiskRule values")
        if len({rule.rule_id for rule in self.rules}) != len(self.rules):
            raise ValueError("risk rule IDs must be unique")
        supported={"total_return","cagr","annualized_volatility","sharpe_ratio","sortino_ratio","maximum_drawdown","historical_var_95","historical_cvar_95","historical_var_99","historical_cvar_99","portfolio_beta","tracking_error","information_ratio","rolling_volatility","rolling_return","time_weighted_return","money_weighted_return","simple_value_change","equity_exposure","fixed_income_exposure","cash_exposure","instrument_concentration","sector_concentration","allocation_drift","turnover","single_instrument_exposure"}
        unknown={rule.metric for rule in self.rules}-supported
        if unknown:
            raise ValueError(f"unsupported risk metric(s) in rules: {', '.join(sorted(unknown))}")


@dataclass(frozen=True)
class Alert:
    alert_id: str
    client_id: str
    rule_id: str
    severity: str
    timestamp: datetime
    observed_value: float
    configured_threshold: float
    evaluation_period: str
    explanation: str
    data_provenance: tuple[Mapping[str, str], ...]
    resolution_status: str = "OPEN"


class RiskMonitor:
    def __init__(self, rules: RiskRules):
        self.rules = rules
        self._recent: dict[tuple[str, str], datetime] = {}

    def evaluate(self, report: RiskReport, *, as_of: datetime) -> tuple[Alert, ...]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        alerts=[]
        for rule in self.rules.rules:
            metric=report.metrics.get(rule.metric)
            if rule.metric == "cash_exposure" and report.allocation is not None:
                value=report.allocation.get("cash")
            elif rule.metric == "equity_exposure" and report.allocation is not None:
                value=report.allocation.get("equity")
            elif rule.metric == "fixed_income_exposure" and report.allocation is not None:
                value=report.allocation.get("fixed_income")
            elif rule.metric == "single_instrument_exposure" and report.instrument_exposures is not None:
                value=max(report.instrument_exposures.values(),default=None)
            elif rule.metric == "allocation_drift" and report.asset_allocation_drift is not None:
                value=max((abs(item) for item in report.asset_allocation_drift.values()),default=None)
            elif rule.metric == "turnover":
                value=report.portfolio_turnover.value
            else:
                value=metric.value if metric and metric.status=="available" else None
            if value is None:
                continue
            breached=value>rule.threshold if rule.direction=="max" else value<rule.threshold
            if not breached:
                continue
            key=(report.client_id,rule.rule_id)
            previous=self._recent.get(key)
            if previous and as_of-previous<timedelta(seconds=self.rules.cooldown_seconds):
                continue
            self._recent[key]=as_of
            material=f"{report.client_id}|{rule.rule_id}|{as_of.isoformat()}|{self.rules.version}"
            alerts.append(Alert(sha256(material.encode()).hexdigest()[:24],report.client_id,rule.rule_id,
                rule.severity,as_of,float(value),rule.threshold,
                f"{report.evaluation_timestamp.isoformat()} through {as_of.isoformat()}",
                f"{rule.metric} observed {value:.6g}; configured {rule.direction} threshold is {rule.threshold:.6g}.",
                tuple(lineage for metric in report.metrics.values() for lineage in metric.provenance),"OPEN"))
        return tuple(alerts)
