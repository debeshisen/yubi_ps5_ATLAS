"""Realized-NAV analytics for the isolated historical accounting ledger.

This module is read-only. Financial balances stay integer paise in ``NAVResult``;
floating point is used only for statistical ratios and is never written to the ledger.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from math import ceil, isfinite, sqrt
from statistics import mean, stdev
from types import MappingProxyType
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from atlas.backtest.accounting import LedgerEvent, NAVResult
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.risk.analytics import RiskAnalytics

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class BacktestAnalyticsConfig:
    """Explicit annual assumptions; rates are decimal fractions (e.g. .06 = 6%)."""

    risk_free_rate_annual: float
    minimum_acceptable_return_annual: float
    sessions_per_year: int
    var_confidence: float

    def __post_init__(self) -> None:
        for name in ("risk_free_rate_annual", "minimum_acceptable_return_annual", "var_confidence"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not 0 < self.var_confidence < 1:
            raise ValueError("var_confidence must be strictly between zero and one")
        if isinstance(self.sessions_per_year, bool) or not isinstance(self.sessions_per_year, int) or self.sessions_per_year <= 0:
            raise ValueError("sessions_per_year must be a positive integer")


@dataclass(frozen=True)
class MetricResult:
    name: str
    value: float | int | None
    status: str
    reason: str | None
    methodology: str
    configuration: Mapping[str, str]
    observation_count: int
    period_start: date | None
    period_end: date | None
    benchmark_reference: str | None = None
    excluded_sessions: tuple[date, ...] = ()
    provenance: tuple[Mapping[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.status not in {"AVAILABLE", "UNAVAILABLE", "RESTRICTED"}:
            raise ValueError("unsupported metric status")
        if self.value is not None and (isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not isfinite(self.value)):
            raise ValueError("metric value must be finite or None")
        if isinstance(self.observation_count, bool) or not isinstance(self.observation_count, int) or self.observation_count < 0:
            raise ValueError("observation_count must be a non-negative integer")
        if self.status == "AVAILABLE" and self.value is None:
            raise ValueError("available metric must have a value")
        if self.status != "AVAILABLE" and not self.reason:
            raise ValueError("unavailable and restricted metrics require a reason")
        object.__setattr__(self, "configuration", MappingProxyType(dict(self.configuration)))
        object.__setattr__(self, "excluded_sessions", tuple(self.excluded_sessions))
        object.__setattr__(self, "provenance", tuple(MappingProxyType(dict(item)) for item in self.provenance))


@dataclass(frozen=True)
class DailyPortfolioReturn:
    session_date: date
    value: float
    external_flow_paise: int


@dataclass(frozen=True)
class BacktestAnalyticsResult:
    metrics: Mapping[str, MetricResult]
    daily_returns: tuple[DailyPortfolioReturn, ...]
    cumulative_wealth: tuple[tuple[date, float], ...]
    benchmark_returns: Mapping[str, tuple[tuple[date, float], ...]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "metrics", MappingProxyType(dict(self.metrics)))
        object.__setattr__(self, "daily_returns", tuple(self.daily_returns))
        object.__setattr__(self, "cumulative_wealth", tuple(self.cumulative_wealth))
        object.__setattr__(self, "benchmark_returns", MappingProxyType({k: tuple(v) for k, v in self.benchmark_returns.items()}))


class BacktestAnalytics:
    """Calculate metrics from realized ledger valuations and PIT benchmark closes."""

    _FLAGS = {QualityFlag.MISSING, QualityFlag.INVALID, QualityFlag.STALE, QualityFlag.DUPLICATE,
              QualityFlag.SOURCE_UNVERIFIED, QualityFlag.SYNTHETIC}

    def __init__(self, config: BacktestAnalyticsConfig, *, tri_id: str = "NIFTY:50:TRI",
                 pr_id: str = "NIFTY:50:PR") -> None:
        if not isinstance(config, BacktestAnalyticsConfig):
            raise TypeError("config must be BacktestAnalyticsConfig with explicit assumptions")
        if not tri_id or not pr_id or tri_id == pr_id:
            raise ValueError("TRI and PR benchmark IDs must be distinct and non-empty")
        self.config, self.tri_id, self.pr_id = config, tri_id, pr_id

    def calculate(self, valuations: Sequence[NAVResult], events: Sequence[LedgerEvent], *,
                  calendar_sessions: Sequence[date], as_of: datetime,
                  benchmark_observations: Sequence[MarketObservation] = (),
                  total_return_eligibility: str = "UNAVAILABLE",
                  eligibility_reasons: Sequence[str] = ()) -> BacktestAnalyticsResult:
        self._aware(as_of, "as_of")
        sessions = tuple(calendar_sessions)
        if tuple(sorted(set(sessions))) != sessions:
            raise ValueError("calendar_sessions must be strictly increasing and unique")
        if any(not isinstance(x, date) or isinstance(x, datetime) for x in sessions):
            raise TypeError("calendar_sessions must contain dates")
        ordered = tuple(sorted(valuations, key=lambda x: x.session_date))
        if len({x.session_date for x in ordered}) != len(ordered):
            raise ValueError("valuations must be unique by session")
        if any(x.session_date not in sessions for x in ordered):
            raise ValueError("valuation session is not in the supplied exchange calendar")
        calendar_index = {d: i for i, d in enumerate(sessions)}
        provenance = self._valuation_provenance(events)
        flows: dict[date, int] = {}
        flow_timestamps: list[tuple[datetime, int]] = []
        total_cost = turnover = 0
        for event in events:
            self._aware(event.occurred_at, "ledger event timestamp")
            if event.occurred_at > as_of:
                raise ValueError("ledger event occurs after analytics as_of")
            if event.session_date not in calendar_index:
                raise ValueError("ledger event session is not in the supplied exchange calendar")
            if event.event_type == "CASH_FLOW":
                amount = event.payload.get("amount_paise")
                if isinstance(amount, bool) or not isinstance(amount, int):
                    raise ValueError("ledger external flow must be integer paise")
                flows[event.session_date] = flows.get(event.session_date, 0) + amount
                flow_timestamps.append((event.occurred_at, amount))
            elif event.event_type == "TRADE":
                total_cost += int(event.payload.get("fee_paise", 0)) + int(event.payload.get("slippage_paise", 0))
                turnover += int(event.payload.get("gross_notional_paise", 0))

        valid = [v for v in ordered if v.status == "AVAILABLE" and v.nav_paise is not None and v.nav_paise > 0]
        invalid = [v for v in ordered if v not in valid]
        gap_sessions: set[date] = set()
        valid_dates = [v.session_date for v in valid]
        for a, b in zip(valid_dates, valid_dates[1:]):
            if calendar_index[b] - calendar_index[a] != 1:
                gap_sessions.update(sessions[calendar_index[a] + 1:calendar_index[b] + 1])
        path_ok = len(valid) >= 2 and not invalid and not gap_sessions
        reason = None
        if len(valid) < 2:
            reason = "at least two positive, available NAV valuations are required"
        elif invalid:
            reason = "unavailable or non-positive NAV prevents returns across the valuation gap"
        elif gap_sessions:
            reason = "missing exchange-session NAV prevents daily returns; no interpolation is performed"
        start = valid[0].session_date if valid else None
        end = valid[-1].session_date if valid else None
        if start is not None and end is not None:
            missing_flow_dates = sorted(d for d in flows if start < d < end and d not in set(valid_dates))
            if missing_flow_dates:
                path_ok = False
                reason = "external cash flow has no same-session post-flow NAV: " + ", ".join(d.isoformat() for d in missing_flow_dates)
        returns: list[DailyPortfolioReturn] = []
        if path_ok:
            for previous, current in zip(valid, valid[1:]):
                flow = 0 if current.session_date == end else flows.get(current.session_date, 0)
                pre_flow_nav = current.nav_paise - flow
                if pre_flow_nav <= 0:
                    path_ok = False
                    reason = f"external flow makes pre-flow NAV non-positive on {current.session_date}"
                    returns.clear()
                    break
                value = pre_flow_nav / previous.nav_paise - 1
                if not isfinite(value):
                    path_ok = False
                    reason = "daily return is non-finite"
                    returns.clear()
                    break
                returns.append(DailyPortfolioReturn(current.session_date, value, flow))
        rvals = [x.value for x in returns]
        count, cfg, prov = len(rvals), self._config_map(), provenance
        metrics: dict[str, MetricResult] = {}

        def add(name: str, value: float | int | None, method: str, n: int = count,
                status: str | None = None, why: str | None = None, *, ref: str | None = None,
                excluded: tuple[date, ...] = ()) -> None:
            if isinstance(value, float) and not isfinite(value):
                value = None
                status = "UNAVAILABLE"
                why = "calculation produced a non-finite statistical result"
            resolved = status or ("AVAILABLE" if value is not None else "UNAVAILABLE")
            explanation = why or (None if resolved == "AVAILABLE" else reason or "insufficient observations or zero denominator")
            metrics[name] = MetricResult(name, value, resolved, explanation, method, cfg, n, start, end, ref, excluded, prov)

        compounded = self._product(rvals) - 1 if path_ok else None
        add("daily_return_observations", count if path_ok else None, "count of exact consecutive-session post-flow daily returns", n=count,
            status="AVAILABLE" if path_ok else "UNAVAILABLE", why=reason)
        add("cumulative_return", compounded, "geometric link of post-flow daily simple returns")
        add("time_weighted_return", compounded, "product(1 + daily post-flow return) - 1; endpoint flows excluded")

        # Reuse Phase 6's investor-sign convention and bounded bisection solver.
        xirr_value = None
        xirr_reason = reason
        if path_ok and len(valid) >= 2:
            opening, terminal = valid[0], valid[-1]
            opening_time = self._valuation_time(events, opening.session_date)
            terminal_time = self._valuation_time(events, terminal.session_date)
            # Phase 6 accepts account-perspective deposits-positive/withdrawals-negative
            # and converts these to investor-perspective signs internally.
            interior = [(t, amount) for t, amount in flow_timestamps if opening_time < t < terminal_time]
            helper = RiskAnalytics(sessions_per_year=self.config.sessions_per_year,
                                   risk_free_rate=self.config.risk_free_rate_annual,
                                   downside_target_annual=self.config.minimum_acceptable_return_annual)
            metric = helper._money_weighted_return(
                [(opening_time, opening.nav_paise), (terminal_time, terminal.nav_paise)], interior, (), set())
            xirr_value = metric.value if metric.status == "available" else None
            xirr_reason = None if xirr_value is not None else metric.explanation
        add("xirr", xirr_value, "Phase 6 investor-perspective XIRR by bounded bisection; opening/terminal post-flow NAV and only strict-interior external flows", status="AVAILABLE" if xirr_value is not None else "UNAVAILABLE", why=xirr_reason)

        span_days = (end - start).days if start and end else 0
        cagr = (1 + compounded) ** (365.25 / span_days) - 1 if compounded is not None and span_days > 0 and 1 + compounded > 0 else None
        add("cagr", cagr, "(1 + TWR) ** (365.25 / elapsed_calendar_days) - 1")
        vol = stdev(rvals) * sqrt(self.config.sessions_per_year) if path_ok and len(rvals) >= 2 else None
        add("annualized_volatility", vol, "sample_std(daily post-flow returns) * sqrt(sessions_per_year)")
        sharpe = ((mean(rvals) - self.config.risk_free_rate_annual / self.config.sessions_per_year) / stdev(rvals) * sqrt(self.config.sessions_per_year)
                  if path_ok and len(rvals) >= 2 and stdev(rvals) > 0 else None)
        add("sharpe_ratio", sharpe, "(mean(daily return) - annual risk-free/sessions) / sample_std * sqrt(sessions)")
        downside = [min(0.0, x - self.config.minimum_acceptable_return_annual / self.config.sessions_per_year) for x in rvals]
        downside_dev = sqrt(sum(x*x for x in downside) / len(rvals)) * sqrt(self.config.sessions_per_year) if path_ok and len(rvals) >= 2 else None
        sortino = ((mean(rvals) * self.config.sessions_per_year - self.config.minimum_acceptable_return_annual) / downside_dev
                   if downside_dev and downside_dev > 0 else None)
        add("sortino_ratio", sortino, "(mean(daily return)*sessions - MAR) / sqrt(mean(min(0,r-MAR/sessions)^2)*sessions)")

        wealth = 1.0
        peak = 1.0  # Opening portfolio valuation is the initial peak.
        peak_index = 0
        max_dd = 0.0
        max_duration = 0
        duration = 0
        wealth_path: list[tuple[date, float]] = [(start, wealth)] if start else []
        if path_ok:
            for index, item in enumerate(returns, 1):
                wealth *= 1 + item.value
                wealth_path.append((item.session_date, wealth))
                if wealth >= peak:
                    peak, peak_index, duration = wealth, index, 0
                else:
                    duration = index - peak_index
                    max_dd = max(max_dd, (peak - wealth) / peak)
                    max_duration = max(max_duration, duration)
        add("maximum_drawdown", max_dd if path_ok else None, "maximum peak-to-trough decline in linked wealth, including opening NAV")
        add("maximum_drawdown_duration_sessions", max_duration if path_ok else None, "maximum exchange sessions from prior wealth peak through trough")
        if path_ok and len(rvals) >= 2:
            losses = sorted(-x for x in rvals)
            var_index = max(0, min(len(losses)-1, ceil(len(losses)*self.config.var_confidence)-1))
            var_value = losses[var_index]
            cvar_value = mean(x for x in losses if x >= var_value)
        else:
            var_value = cvar_value = None
        add("historical_var", var_value, f"positive loss nearest-rank empirical quantile at confidence {self.config.var_confidence:g}")
        add("historical_cvar", cvar_value, "mean empirical loss at or beyond historical VaR")
        add("total_transaction_costs_paise", total_cost, "sum of realized trade fees and slippage in ledger integer paise", n=sum(e.event_type == "TRADE" for e in events))
        add("turnover_paise", turnover, "sum of realized gross trade notionals in ledger integer paise", n=sum(e.event_type == "TRADE" for e in events))

        benchmarks: dict[str, tuple[tuple[date, float], ...]] = {}
        for benchmark_id, label, mandatory in ((self.tri_id, "TRI", True), (self.pr_id, "PR", False)):
            b_returns, b_prov, rejected = self._benchmark_series(benchmark_observations, benchmark_id, sessions, as_of)
            benchmark_pairs = tuple(sorted(b_returns.items()))
            benchmarks[benchmark_id] = benchmark_pairs
            common_dates = sorted(set(x.session_date for x in returns) & set(b_returns)) if path_ok else []
            aligned = [(next(x.value for x in returns if x.session_date == d), b_returns[d]) for d in common_dates]
            excluded = tuple(d for d in (x.session_date for x in returns) if d not in b_returns) + rejected
            refprov = tuple(prov + b_prov)
            if len(aligned) >= 2:
                p, b = [x for x, _ in aligned], [y for _, y in aligned]
                varb = stdev(b) ** 2
                beta = sum((x-mean(p))*(y-mean(b)) for x,y in aligned)/(len(aligned)-1)/varb if varb else None
                active = [x-y for x,y in aligned]
                te = stdev(active) * sqrt(self.config.sessions_per_year)
                ir = mean(active) * self.config.sessions_per_year / te if te else None
                b_total = self._product([benchmark_return for _, benchmark_return in aligned])-1
            else:
                beta = te = ir = b_total = None
            state = "AVAILABLE" if len(aligned) >= 2 else "UNAVAILABLE"
            why = None if state == "AVAILABLE" else f"fewer than two exact common eligible portfolio/{label} return sessions"
            reference = f"{label}:{benchmark_id}"
            for metric_name, val, method in ((f"benchmark_{label.lower()}_return", b_total, "product(1 + exact-date benchmark returns) - 1"),
                                             (f"beta_{label.lower()}", beta, "sample covariance(portfolio, benchmark) / sample variance(benchmark)"),
                                             (f"tracking_error_{label.lower()}", te, "sample_std(daily active return) * sqrt(sessions_per_year)"),
                                             (f"information_ratio_{label.lower()}", ir, "mean(daily active return) * sessions_per_year / annualized tracking error")):
                metrics[metric_name] = MetricResult(metric_name, val, "AVAILABLE" if val is not None else "UNAVAILABLE",
                    None if val is not None else (why or "zero denominator makes this metric unavailable"), method,
                    cfg, len(aligned), common_dates[0] if common_dates else start,
                    common_dates[-1] if common_dates else end, reference, excluded, refprov)
            if mandatory and total_return_eligibility != "ELIGIBLE":
                old = metrics[f"benchmark_tri_return"]
                metrics["benchmark_tri_return"] = MetricResult(old.name, None, "RESTRICTED",
                    "; ".join(eligibility_reasons) or "complete corporate-action accounting has not been established",
                    old.methodology, cfg, old.observation_count, old.period_start, old.period_end,
                    old.benchmark_reference, old.excluded_sessions, old.provenance)
                # Portfolio-vs-TRI statistics are also restricted: a selected/incomplete
                # account path cannot support a complete total-return comparison.
                for key in ("beta_tri", "tracking_error_tri", "information_ratio_tri"):
                    old = metrics[key]
                    metrics[key] = MetricResult(old.name, None, "RESTRICTED", "; ".join(eligibility_reasons) or "complete total-return accounting is unavailable",
                        old.methodology, cfg, old.observation_count, old.period_start, old.period_end,
                        old.benchmark_reference, old.excluded_sessions, old.provenance)

        if total_return_eligibility != "ELIGIBLE":
            restriction = "; ".join(eligibility_reasons) or "complete corporate-action accounting has not been established"
            for key in ("cumulative_return", "time_weighted_return", "xirr", "cagr",
                        "annualized_volatility", "sharpe_ratio", "sortino_ratio", "maximum_drawdown",
                        "maximum_drawdown_duration_sessions", "historical_var", "historical_cvar"):
                old = metrics[key]
                metrics[key] = MetricResult(old.name, None, "RESTRICTED", restriction, old.methodology,
                    cfg, old.observation_count, old.period_start, old.period_end, old.benchmark_reference,
                    old.excluded_sessions, old.provenance)

        return BacktestAnalyticsResult(metrics, tuple(returns), tuple(wealth_path), benchmarks)

    def _config_map(self) -> Mapping[str, str]:
        return {"risk_free_rate_annual": str(self.config.risk_free_rate_annual),
                "minimum_acceptable_return_annual": str(self.config.minimum_acceptable_return_annual),
                "sessions_per_year": str(self.config.sessions_per_year),
                "var_confidence": str(self.config.var_confidence)}

    @staticmethod
    def _aware(value: datetime, name: str) -> None:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be timezone-aware")

    @staticmethod
    def _valuation_provenance(events: Sequence[LedgerEvent]) -> tuple[Mapping[str, str], ...]:
        result = []
        for event in events:
            if event.event_type == "VALUATION":
                bars = event.payload.get("bars", {})
                if isinstance(bars, Mapping):
                    for iid, data in bars.items():
                        if isinstance(data, Mapping):
                            result.append({"instrument_id": str(iid), "source": str(data.get("source", "")),
                                           "raw_file_sha256": str(data.get("raw_file_sha256", "")),
                                           "session": event.session_date.isoformat(),
                                           "observed_at": str(data.get("observed_at", "")),
                                           "available_at": str(data.get("available_at", ""))})
        return tuple(result)

    @staticmethod
    def _valuation_time(events: Sequence[LedgerEvent], session: date) -> datetime:
        match = next((e.occurred_at for e in events if e.session_date == session and e.event_type == "VALUATION"), None)
        if match is None:
            # A valid NAV may be supplied directly; use a consistent aware session endpoint.
            return datetime.combine(session, datetime.min.time(), IST)
        return match

    def _benchmark_series(self, observations: Sequence[MarketObservation], instrument_id: str,
                          sessions: Sequence[date], as_of: datetime):
        calendar = set(sessions)
        values: dict[date, float] = {}
        rejected: list[date] = []
        provenance: list[Mapping[str, str]] = []
        seen: set[date] = set()
        duplicates: set[date] = set()
        for row in observations:
            if row.instrument_id != instrument_id:
                continue
            self._aware(row.observed_at, "benchmark observation timestamp")
            if row.available_at is None:
                rejected.append(row.observed_at.astimezone(IST).date())
                continue
            self._aware(row.available_at, "benchmark availability timestamp")
            if row.observed_at > as_of or row.available_at > as_of:
                rejected.append(row.observed_at.astimezone(IST).date())
                continue
            session = row.observed_at.astimezone(IST).date()
            if (session not in calendar or row.kind is not ObservationKind.HISTORICAL
                    or row.quality_flags & self._FLAGS or row.currency != "INDEX" or row.unit != "index_points"):
                rejected.append(session)
                continue
            if session in seen or session in duplicates:
                values.pop(session, None)
                duplicates.add(session)
                rejected.append(session)
                continue
            if isinstance(row.value, bool) or not isinstance(row.value, (int, Decimal)) or not isfinite(float(row.value)) or row.value <= 0:
                rejected.append(session)
                continue
            seen.add(session)
            values[session] = float(row.value)
            provenance.append({"instrument_id": instrument_id, "source": row.source,
                               "observed_at": row.observed_at.isoformat(), "available_at": row.available_at.isoformat(),
                               **dict(row.provenance)})
        result: dict[date, float] = {}
        index = {d:i for i,d in enumerate(sessions)}
        for session, price in values.items():
            i = index[session]
            if i == 0:
                continue
            previous = sessions[i-1]
            if previous in values:
                result[session] = price / values[previous] - 1
        return result, tuple(provenance), tuple(sorted(set(rejected)))

    @staticmethod
    def _product(values: Sequence[float]) -> float:
        result = 1.0
        for value in values:
            result *= 1 + value
        return result if isfinite(result) else float("nan")
