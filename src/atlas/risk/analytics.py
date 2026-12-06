"""Historical-series risk analytics. Statistical floats never feed portfolio accounting."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from math import ceil, isfinite, sqrt
import json
from statistics import mean, stdev
from typing import Mapping, Sequence
from types import MappingProxyType

from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.models import expected_currency_unit
from atlas.models import Instrument, PortfolioSnapshot


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None
    status: str
    explanation: str
    period_start: datetime | None
    period_end: datetime | None
    frequency: str
    observation_count: int
    methodology: str
    provenance: tuple[Mapping[str, str], ...]
    quality: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self,"provenance",tuple(MappingProxyType(dict(row)) for row in self.provenance))


@dataclass(frozen=True)
class RiskReport:
    client_id: str
    evaluation_timestamp: datetime
    metrics: Mapping[str, Metric]
    allocation: Mapping[str, float] | None
    instrument_exposures: Mapping[str, float] | None
    sector_exposures: Mapping[str, float] | None
    liquidity_indicators: Mapping[str, float] | None
    asset_allocation_drift: Mapping[str, float] | None
    portfolio_turnover: Metric
    data_classification: str
    notes: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self,"metrics",MappingProxyType(dict(self.metrics)))
        for name in ("allocation","instrument_exposures","sector_exposures","liquidity_indicators","asset_allocation_drift"):
            value=getattr(self,name)
            if value is not None: object.__setattr__(self,name,MappingProxyType(dict(value)))


class RiskAnalytics:
    """Calculate descriptive metrics from validated, available observations only.

    Daily observations are sampled into close-to-close simple returns. Annualization
    uses 252 sessions; Sharpe/Sortino accept an explicit annual risk-free rate. VaR
    reports the positive loss quantile and CVaR averages losses at or beyond it.
    """

    def __init__(self, *, sessions_per_year: int = 252, risk_free_rate: float = 0.0,
                 downside_target_annual: float = 0.0, rolling_window: int = 21):
        if sessions_per_year <= 0 or rolling_window < 2:
            raise ValueError("sessions_per_year must be positive and rolling_window at least 2")
        if not isinstance(risk_free_rate, (int, float)) or not isinstance(downside_target_annual, (int, float)):
            raise TypeError("statistical rate assumptions must be numeric")
        if not isfinite(risk_free_rate) or not isfinite(downside_target_annual):
            raise ValueError("statistical rate assumptions must be finite")
        self.sessions_per_year = sessions_per_year
        self.risk_free_rate = float(risk_free_rate)
        self.downside_target_annual = float(downside_target_annual)
        self.rolling_window = rolling_window

    def analyze(self, client_id: str, snapshot: PortfolioSnapshot, instruments: Mapping[str, Instrument],
                observations: Sequence[MarketObservation], *, as_of: datetime,
                benchmark_observations: Sequence[MarketObservation] = (),
                target_allocation: Mapping[str, float] | None = None,
                turnover_paise: int | None = None, initial_investment_paise: int | None = None,
                cash_flows: Sequence[tuple[datetime, int]] = (),
                valuation_points: Sequence[tuple[datetime, int]] = ()) -> RiskReport:
        self._aware(as_of)
        if any(not isinstance(value, (int, float)) for value in (self.risk_free_rate, self.downside_target_annual)):
            raise TypeError("risk-free and downside target assumptions must be numeric")
        valuation_points = self._validated_valuation_points(valuation_points, as_of)
        if not isinstance(cash_flows,(tuple,list)):
            raise TypeError("cash_flows must contain (aware timestamp, integer paise amount) pairs")
        for item in cash_flows:
            if not isinstance(item,(tuple,list)) or len(item)!=2:
                raise ValueError("each cash flow must be a timestamp and integer paise amount")
            timestamp, amount = item
            self._aware(timestamp)
            if timestamp > as_of or not isinstance(amount, int) or isinstance(amount, bool):
                raise ValueError("cash flows must be integer paise and no later than as_of")
        if snapshot.client_id != client_id:
            raise ValueError("snapshot client ID does not match risk report client ID")
        self._require_asof(observations, as_of)
        self._require_asof(benchmark_observations, as_of)
        eligible_prices=[row for row in observations if self._valid_price(row,instruments)]
        timestamp_counts={}
        for row in eligible_prices: timestamp_counts[(row.instrument_id,row.observed_at)]=timestamp_counts.get((row.instrument_id,row.observed_at),0)+1
        duplicates={key for key,count in timestamp_counts.items() if count>1}
        valid = [row for row in eligible_prices if row.kind is ObservationKind.HISTORICAL and (row.instrument_id,row.observed_at) not in duplicates]
        grouped: dict[str, list[MarketObservation]] = {}
        for row in valid:
            grouped.setdefault(row.instrument_id, []).append(row)
        for values in grouped.values():
            values.sort(key=lambda row: row.observed_at)
        valuation_grouped: dict[str,list[MarketObservation]]={}
        for row in observations:
            if self._valid_price(row,instruments) and (row.instrument_id,row.observed_at) not in duplicates:
                valuation_grouped.setdefault(row.instrument_id,[]).append(row)
        for values in valuation_grouped.values():
            values.sort(key=lambda row:row.observed_at)
        held = tuple(snapshot.positions)
        portfolio_returns, return_dates, sources, quality = self._portfolio_returns(snapshot.positions, grouped, snapshot.cash_paise)
        historical_present = bool(valid)
        synthetic_present = any(row.kind is ObservationKind.SYNTHETIC and self._valid_price(row,instruments) for row in observations)
        quality.update(flag.value for row in observations for flag in row.quality_flags)
        quality.update(f"invalid, unverified, or unknown instrument/unit observation excluded: {row.instrument_id}" for row in observations if not self._valid_price(row,instruments))
        if duplicates: quality.add("duplicate instrument observation timestamps excluded")
        if not historical_present and synthetic_present:
            quality.add("synthetic observations excluded from historical performance metrics")
        metrics = self._performance_metrics(portfolio_returns, return_dates, sources, quality)
        benchmark = self._benchmark_returns(benchmark_observations)
        metrics.update(self._benchmark_metrics(portfolio_returns, return_dates, sources, benchmark))
        metrics.update(self._rolling_metrics(portfolio_returns, return_dates, sources, quality))
        metrics["time_weighted_return"] = self._time_weighted_return(valuation_points, cash_flows, sources, quality)
        metrics["money_weighted_return"] = self._money_weighted_return(valuation_points, cash_flows, sources, quality)
        metrics["simple_value_change"] = self._simple_change(valuation_points, sources, quality)
        source_lineage=tuple({"source":row.source,"classification":row.kind.value,
            "instrument_id":row.instrument_id,"observed_at":row.observed_at.isoformat(),
            "available_at":row.available_at.isoformat() if row.available_at else "",
            "provenance":json.dumps(dict(row.provenance),sort_keys=True,separators=(",",":")),
            "quality_flags":",".join(sorted(flag.value for flag in row.quality_flags))}
            for row in observations)
        for key,metric in tuple(metrics.items()):
            metrics[key]=replace(metric,provenance=source_lineage)
        allocation, exposure, sectors, notes = self._exposures(snapshot, instruments, valuation_grouped)
        drift = None if allocation is None or target_allocation is None else {
            key: allocation.get(key, 0.0) - float(target_allocation.get(key, 0.0))
            for key in sorted(set(allocation) | set(target_allocation))}
        liquidity=self._liquidity(snapshot,instruments,valuation_grouped,allocation)
        if turnover_paise is not None and (isinstance(turnover_paise, bool) or not isinstance(turnover_paise, int) or turnover_paise < 0):
            raise ValueError("turnover_paise must be a non-negative integer or None")
        if initial_investment_paise is not None and (isinstance(initial_investment_paise, bool) or not isinstance(initial_investment_paise, int)):
            raise TypeError("initial_investment_paise must be an integer or None")
        turnover_available = turnover_paise is not None and initial_investment_paise is not None and initial_investment_paise > 0
        turnover = self._metric("turnover", turnover_paise / initial_investment_paise if turnover_available else None,
            "available" if turnover_available else "unavailable",
            "Rolling executed gross notional divided by initial invested capital.", None, as_of,
            "trading_session_window", 0, "turnover_paise / initial_investment_paise", (), ())
        for name, value, method in (
            ("equity_exposure", allocation.get("equity") if allocation else None, "equity and equity mutual fund marked value / total portfolio value"),
            ("fixed_income_exposure", allocation.get("fixed_income") if allocation else None, "government security and treasury bill marked value / total portfolio value"),
            ("cash_exposure", allocation.get("cash") if allocation else None, "integer-paise cash / total portfolio value"),
            ("instrument_concentration", max(exposure.values(),default=None) if exposure else None, "maximum individual holding / total portfolio value"),
            ("sector_concentration", max(sectors.values(),default=None) if sectors else None, "maximum configured sector exposure / total portfolio value"),
            ("allocation_drift", max((abs(value) for value in drift.values()),default=None) if drift else None, "maximum absolute asset-bucket deviation from target allocation")):
            metrics[name]=self._metric(name,value,"available" if value is not None else "unavailable",
                method if value is not None else "Unavailable: a complete current valuation and, for drift, target allocation are required.",
                None,as_of,"snapshot",len(snapshot.positions),method,source_lineage if 'source_lineage' in locals() else (),quality)
        metrics["turnover"]=turnover
        if not any(row.kind is ObservationKind.HISTORICAL for row in observations):
            notes.append("No historical prices are available; synthetic observations are not treated as actual performance.")
        return RiskReport(client_id, as_of, metrics, allocation, exposure, sectors, liquidity, drift, turnover,
                          "mixed" if synthetic_present and historical_present else "synthetic" if synthetic_present else "historical" if historical_present else "unavailable",
                          tuple(notes))

    def _portfolio_returns(self, positions, grouped, cash_paise):
        held=tuple(positions)
        if not held:
            return [], [], (), {"no held instruments; return series unavailable"}
        series = []
        common = None
        sources = set()
        quality = set()
        for iid in held:
            rows = grouped.get(iid, [])
            points = {row.observed_at: float(row.value) for row in rows}
            dates = set(points)
            common = dates if common is None else common & dates
            if len(rows) < 2:
                quality.add(f"insufficient historical price observations for {iid}")
            sources.update(row.source for row in rows)
            quality.update(flag.value for row in rows for flag in row.quality_flags)
            series.append(points)
        dates = sorted(common or ())
        gaps=[(right-left).total_seconds() for left,right in zip(dates,dates[1:])]
        if any(gap<12*3600 or gap>7*86400 for gap in gaps):
            return [], [], tuple(sorted(sources)), quality | {"irregular or missing daily frequency; daily risk metrics unavailable"}
        if len(dates) < 2 or any(len(grouped.get(iid, [])) < 2 for iid in held):
            return [], [], tuple(sorted(sources)), quality | {"aligned historical observations are insufficient"}
        mark_values={iid:self._marked_value_paise(grouped[iid][-1],positions[iid]) for iid in held}
        if any(value is None for value in mark_values.values()):
            return [], [], tuple(sorted(sources)), quality | {"portfolio holdings use unsupported valuation units"}
        total_mark=sum(mark_values.values())+cash_paise
        if total_mark<=0:
            return [], [], tuple(sorted(sources)), quality | {"historical portfolio weights are unavailable"}
        weights=[mark_values[iid]/total_mark for iid in held]
        values = [sum(weights[index]*(series[index][current] / series[index][previous] - 1.0)
                      for index in range(len(series)))
                  for previous, current in zip(dates, dates[1:])]
        return values, dates[1:], tuple(sorted(sources)), quality

    def _performance_metrics(self, returns, dates, sources, quality):
        count = len(returns)
        start = dates[0] if dates else None
        end = dates[-1] if dates else None
        result = {}
        total = self._product(returns) - 1 if count >= 2 else None
        insufficient="; ".join(sorted(quality)) or "at least two aligned historical return observations are required"
        span_years = ((end - start).total_seconds() / (86400 * 365.25)) if start and end else 0
        cagr = (self._product(returns) ** (1 / span_years) - 1) if total is not None and span_years > 0 and self._product(returns) > 0 else None
        result["total_return"] = self._metric("total_return", total, "available" if total is not None else "unavailable",
            "Compounded portfolio return across aligned daily return observations." if total is not None else f"Unavailable: {insufficient}.", start, end, "daily", count, "product(1 + daily_return) - 1", sources, quality)
        result["cagr"] = self._metric("cagr", cagr, "available" if cagr is not None else "unavailable",
            "Annualized compounded return over elapsed calendar time." if cagr is not None else f"Unavailable: positive elapsed calendar span and valid compounded returns are required; {insufficient}.", start, end, "daily", count, "(1 + total_return) ** (1 / elapsed_years) - 1", sources, quality)
        vol = stdev(returns) * sqrt(self.sessions_per_year) if count >= 2 else None
        mean_return = mean(returns) if count else None
        sharpe = ((mean_return - self.risk_free_rate / self.sessions_per_year) / stdev(returns) * sqrt(self.sessions_per_year)) if count >= 2 and stdev(returns) > 0 else None
        downside = [min(0.0, value - self.downside_target_annual / self.sessions_per_year) for value in returns]
        downside_dev = sqrt(sum(value * value for value in downside) / count) * sqrt(self.sessions_per_year) if count >= 2 else None
        sortino = ((mean_return * self.sessions_per_year - self.downside_target_annual) / downside_dev) if mean_return is not None and downside_dev and downside_dev > 0 else None
        result["annualized_volatility"] = self._metric("annualized_volatility", vol, "available" if vol is not None else "unavailable", "Sample standard deviation of daily returns annualized by sqrt(sessions_per_year)." if vol is not None else f"Unavailable: at least two aligned returns are required; {insufficient}.", start, end, "daily", count, "sample_std(daily_returns) * sqrt(252)", sources, quality)
        result["sharpe_ratio"] = self._metric("sharpe_ratio", sharpe, "available" if sharpe is not None else "unavailable", f"Annualized excess arithmetic mean return over risk-free rate {self.risk_free_rate:g}; undefined at zero volatility or fewer than two returns.", start, end, "daily", count, "(mean(daily_return) - risk_free_rate/252) / sample_std * sqrt(252)", sources, quality)
        result["sortino_ratio"] = self._metric("sortino_ratio", sortino, "available" if sortino is not None else "unavailable", f"Annualized arithmetic return over target {self.downside_target_annual:g}, divided by downside deviation.", start, end, "daily", count, "(mean_daily*252 - target) / sqrt(mean(min(0, r-target/252)^2)*252)", sources, quality)
        if count:
            wealth = peak = 1.0
            drawdown = 0.0
            for value in returns:
                wealth *= 1 + value
                peak = max(peak, wealth)
                drawdown = max(drawdown, (peak - wealth) / peak)
            losses = sorted(-value for value in returns)
            var95, cvar95 = self._tail(losses, .95)
            var99, cvar99 = self._tail(losses, .99)
        else:
            drawdown = var95 = cvar95 = var99 = cvar99 = None
        for name, value, method in (("maximum_drawdown", drawdown, "maximum peak-to-trough compounded wealth decline"),
                                     ("historical_var_95", var95, "empirical nearest-rank 95th percentile of daily losses"),
                                     ("historical_cvar_95", cvar95, "mean empirical daily loss at or beyond 95th percentile"),
                                     ("historical_var_99", var99, "empirical nearest-rank 99th percentile of daily losses"),
                                     ("historical_cvar_99", cvar99, "mean empirical daily loss at or beyond 99th percentile")):
            result[name] = self._metric(name, value, "available" if value is not None else "unavailable", method + ("; lower tail not extrapolated." if count else "; insufficient returns."), start, end, "daily", count, method, sources, quality)
        return result

    def _benchmark_returns(self, rows):
        if len({row.instrument_id for row in rows})>1:
            return {},tuple(sorted({row.source for row in rows}))
        valid = sorted((row.observed_at, float(row.value), row.source) for row in rows if row.kind is ObservationKind.HISTORICAL and self._valid_numeric_price(row) and not row.quality_flags.intersection({QualityFlag.MISSING, QualityFlag.INVALID, QualityFlag.STALE,QualityFlag.DUPLICATE,QualityFlag.SOURCE_UNVERIFIED}))
        return {current[0]: current[1] / previous[1] - 1 for previous, current in zip(valid, valid[1:])}, tuple(sorted({row.source for row in rows}))

    def _benchmark_metrics(self, returns, dates, sources, benchmark):
        values, benchmark_sources = benchmark
        common = [date for date in dates if date in values]
        paired = [(returns[dates.index(date)], values[date]) for date in common]
        sufficient = len(paired) >= 2
        covariance = sum((a - mean(x for x, _ in paired)) * (b - mean(y for _, y in paired)) for a, b in paired) / (len(paired)-1) if sufficient else 0
        variance = stdev(y for _, y in paired) ** 2 if sufficient else 0
        beta = covariance / variance if sufficient and variance else None
        active = [a - b for a, b in paired]
        te = stdev(active) * sqrt(self.sessions_per_year) if len(active) >= 2 else None
        ir = mean(active) * self.sessions_per_year / te if te else None
        provenance = tuple(sorted(set(sources) | set(benchmark_sources)))
        end = dates[-1] if dates else None
        start = dates[0] if dates else None
        result = {}
        for name, value, method, minimum in (("portfolio_beta", beta, "sample covariance(portfolio, benchmark) / sample variance(benchmark)", 2),
                                             ("tracking_error", te, "sample standard deviation of daily active return * sqrt(252)", 2),
                                             ("information_ratio", ir, "mean daily active return * 252 / annualized tracking error", 2)):
            result[name] = self._metric(name, value, "available" if value is not None else "unavailable", "No sufficiently aligned verified historical benchmark series is available." if value is None else method, start, end, "daily", len(paired), method, provenance, ("benchmark missing or insufficient" if len(paired)<minimum else "",))
        return result

    def _rolling_metrics(self, returns, dates, sources, quality):
        window = self.rolling_window
        rolling_vol = []
        rolling_ret = []
        for index in range(window, len(returns)+1):
            sample = returns[index-window:index]
            rolling_vol.append((dates[index-1], stdev(sample)*sqrt(self.sessions_per_year)))
            rolling_ret.append((dates[index-1], self._product(sample)-1))
        return {
            "rolling_volatility": self._metric("rolling_volatility", rolling_vol[-1][1] if rolling_vol else None, "available" if rolling_vol else "unavailable", f"Latest {window}-observation rolling sample volatility annualized by sqrt(252).", dates[0] if dates else None, dates[-1] if dates else None, f"daily window={window}", len(rolling_vol), "sample_std(window) * sqrt(252)", sources, quality),
            "rolling_return": self._metric("rolling_return", rolling_ret[-1][1] if rolling_ret else None, "available" if rolling_ret else "unavailable", f"Latest compounded return over {window} daily observations.", dates[0] if dates else None, dates[-1] if dates else None, f"daily window={window}", len(rolling_ret), "product(1 + window_returns) - 1", sources, quality)}

    def _time_weighted_return(self, points, flows, sources, quality):
        if len(points) < 2:
            return self._metric("time_weighted_return", None, "unavailable", "At least two valuation points with an immediately pre-flow valuation are required.", None, None, "valuation_period", len(points), "chain subperiod returns around external cash flows", sources, quality)
        ordered = sorted(points)
        flow_times = {when for when, _ in flows}
        if any(when not in {point[0] for point in ordered} for when in flow_times):
            return self._metric("time_weighted_return", None, "unavailable", "Cash flow lacks a valuation immediately at its timestamp; no return is inferred.", ordered[0][0], ordered[-1][0], "valuation_period", len(points), "chain subperiod returns around external cash flows", sources, quality)
        wealth = 1.0
        for (start_time, start_value), (end_time, end_value) in zip(ordered, ordered[1:]):
            end_flow = sum(amount for when, amount in flows if when == end_time)
            pre_flow_end = end_value - end_flow
            if start_value <= 0 or pre_flow_end < 0:
                return self._metric("time_weighted_return", None, "unavailable", "Non-positive subperiod capital prevents a reliable return calculation.", ordered[0][0], ordered[-1][0], "valuation_period", len(points), "chain subperiod returns around external cash flows", sources, quality)
            try:
                wealth *= pre_flow_end / start_value
            except (OverflowError,ZeroDivisionError):
                return self._metric("time_weighted_return", None, "unavailable", "Valuation magnitude exceeds safe statistical numeric range.", ordered[0][0], ordered[-1][0], "valuation_period", len(points), "chain subperiod returns around external cash flows", sources, quality)
        return self._metric("time_weighted_return", wealth-1, "available", "Geometrically linked subperiod returns; valuation points are post-flow and flows at each subperiod end are removed from proceeds.", ordered[0][0], ordered[-1][0], "valuation_period", len(points), "product((post_flow_end_value - external_flow_at_end) / post_flow_start_value) - 1", sources, quality)

    def _money_weighted_return(self, points, flows, sources, quality):
        if len(points) < 2:
            return self._metric("money_weighted_return", None, "unavailable", "Insufficient valuation points for an investor cash-flow return.", None, None, "valuation_period", len(points), "annualized XIRR solved by bisection", sources, quality)
        ordered = sorted(points)
        start_time,start_value=ordered[0]
        end_time,end_value=ordered[-1]
        period=(start_time,end_time)
        if start_value<=0 or end_value<=0:
            return self._metric("money_weighted_return",None,"unavailable","XIRR requires positive opening and terminal post-flow valuations.",start_time,end_time,"valuation_period",len(points),"annualized investor-perspective XIRR with post-flow endpoint values",sources,quality)
        # Valuations are post-flow: endpoint cash flows are already reflected in
        # these values. Only strict interior flows are separate investor flows.
        cash=[(start_time,-start_value)]
        cash.extend((when,-amount) for when,amount in flows if start_time<when<end_time)
        cash.append((end_time,end_value))
        if not any(value > 0 for _, value in cash) or not any(value < 0 for _, value in cash):
            return self._metric("money_weighted_return", None, "unavailable", "Insufficient valuation or intermediate cash-flow signs for investor-perspective XIRR.", start_time, end_time, "valuation_period", len(cash), "annualized investor-perspective XIRR with post-flow endpoint values", sources, quality)
        years = [(when-start_time).total_seconds()/(86400*365.25) for when, _ in cash]
        amounts=[amount for _,amount in cash]
        def npv(rate): return sum(amount / ((1+rate)**year) for amount, year in zip(amounts, years))
        low, high = -.9999, 10.0
        try:
            low_npv,high_npv=npv(low),npv(high)
        except (OverflowError,ZeroDivisionError,ValueError):
            return self._metric("money_weighted_return", None, "unavailable", "Cash-flow magnitude exceeds safe statistical numeric range.", start_time, end_time, "valuation_period", len(cash), "annualized investor-perspective XIRR by bounded bisection", sources, quality)
        if not isfinite(low_npv) or not isfinite(high_npv):
            return self._metric("money_weighted_return", None, "unavailable", "Cash-flow magnitude exceeds safe statistical numeric range.", start_time, end_time, "valuation_period", len(cash), "annualized investor-perspective XIRR by bounded bisection", sources, quality)
        if low_npv==0:
            return self._metric("money_weighted_return",low,"available","Annualized investor money-weighted XIRR using post-flow opening/terminal valuations and strict-interior cash flows.",start_time,end_time,"valuation_period",len(cash),"solve NPV(rate)=0 by bounded bisection",sources,quality)
        if high_npv==0:
            return self._metric("money_weighted_return",high,"available","Annualized investor money-weighted XIRR using post-flow opening/terminal valuations and strict-interior cash flows.",start_time,end_time,"valuation_period",len(cash),"solve NPV(rate)=0 by bounded bisection",sources,quality)
        if (low_npv>0)==(high_npv>0):
            return self._metric("money_weighted_return", None, "unavailable", "No XIRR root was bracketed within [-99.99%, 1000%].", start_time, end_time, "valuation_period", len(cash), "annualized investor-perspective XIRR by bounded bisection", sources, quality)
        for _ in range(150):
            mid=(low+high)/2
            try:
                low_npv,mid_npv=npv(low),npv(mid)
            except (OverflowError,ZeroDivisionError,ValueError):
                return self._metric("money_weighted_return", None, "unavailable", "Cash-flow magnitude exceeds safe statistical numeric range.", start_time, end_time, "valuation_period", len(cash), "annualized investor-perspective XIRR by bounded bisection", sources, quality)
            if not isfinite(low_npv) or not isfinite(mid_npv):
                return self._metric("money_weighted_return",None,"unavailable","Cash-flow magnitude exceeds safe statistical numeric range.",start_time,end_time,"valuation_period",len(cash),"annualized investor-perspective XIRR by bounded bisection",sources,quality)
            if mid_npv==0:
                low=high=mid
                break
            if (low_npv>0)!=(mid_npv>0): high=mid
            else: low=mid
        return self._metric("money_weighted_return", (low+high)/2, "available", "Annualized investor-perspective XIRR: opening post-flow portfolio value is a negative investor flow, strict-interior deposits are negative and withdrawals positive, and terminal post-flow portfolio value is positive; endpoint flows are not counted separately.", start_time, end_time, "valuation_period", len(cash), "solve NPV(rate)=0 using 365.25-day year fractions and bounded bisection", sources, quality)

    def _simple_change(self, points, sources, quality):
        if len(points)<2 or points[0][1] <= 0:
            return self._metric("simple_value_change", None, "unavailable", "At least two positive valuation points are required.", None, None, "valuation_period", len(points), "(ending_value - starting_value) / starting_value", sources, quality)
        start, end=sorted(points)[0], sorted(points)[-1]
        try:
            change=(end[1]-start[1])/start[1]
        except (OverflowError,ZeroDivisionError):
            return self._metric("simple_value_change",None,"unavailable","Valuation magnitude exceeds safe statistical numeric range.",start[0],end[0],"valuation_period",len(points),"(ending_value - starting_value) / starting_value",sources,quality)
        return self._metric("simple_value_change", change, "available", "Simple total portfolio value change; includes external flows and is not investment return.", start[0], end[0], "valuation_period", len(points), "(ending_value - starting_value) / starting_value", sources, quality)

    @classmethod
    def _validated_valuation_points(cls, points, as_of):
        if not isinstance(points, (tuple, list)):
            raise TypeError("valuation_points must contain (aware timestamp, integer paise value) pairs")
        validated=[]
        seen=set()
        for item in points:
            if not isinstance(item,(tuple,list)) or len(item)!=2:
                raise ValueError("each valuation point must be a timestamp and integer paise value")
            timestamp,value=item
            cls._aware(timestamp)
            if timestamp>as_of:
                raise ValueError("valuation points must not be after as_of")
            if isinstance(value,bool) or not isinstance(value,int) or value<0:
                raise ValueError("valuation point values must be non-negative integer paise")
            instant=timestamp.astimezone(timezone.utc)
            if instant in seen:
                raise ValueError("valuation point timestamps must be unique")
            seen.add(instant)
            validated.append((timestamp,value))
        return tuple(sorted(validated,key=lambda point:point[0].astimezone(timezone.utc)))

    def _exposures(self, snapshot, instruments, grouped):
        values = {}
        missing=[]
        for iid, quantity in snapshot.positions.items():
            rows=grouped.get(iid, [])
            if not rows or iid not in instruments:
                missing.append(iid)
            else:
                marked=self._marked_value_paise(rows[-1],quantity)
                if marked is None: missing.append(iid)
                else: values[iid]=marked
        total=snapshot.cash_paise+sum(values.values())
        if missing or total<=0: return None,None,None,[f"Allocation unavailable; missing historical valuation for: {', '.join(missing)}"]
        allocation={"cash":snapshot.cash_paise/total}
        exposures={}
        sectors={}
        for iid,value in values.items():
            instrument=instruments[iid]
            bucket="equity" if instrument.asset_class in {"EQUITY","MUTUAL_FUND"} else "fixed_income" if instrument.asset_class in {"GOVERNMENT_SECURITY","TREASURY_BILL"} else "alternatives"
            allocation[bucket]=allocation.get(bucket,0)+value/total
            exposures[iid]=value/total
            sectors[instrument.sector]=sectors.get(instrument.sector,0)+value/total
        return allocation,exposures,sectors,[]

    def _liquidity(self,snapshot,instruments,grouped,allocation):
        if allocation is None:
            return None
        weights={}
        for iid,quantity in snapshot.positions.items():
            rows=grouped.get(iid,[])
            if not rows or iid not in instruments:
                return None
            amount=self._marked_value_paise(rows[-1],quantity)
            if amount is None:return None
            bucket=instruments[iid].liquidity_class
            weights[bucket]=weights.get(bucket,0.0)+amount
        total=sum(weights.values())+snapshot.cash_paise
        if total<=0:return None
        return {key:value/total for key,value in weights.items()} | {"cash":snapshot.cash_paise/total}

    @staticmethod
    def _valid_numeric_price(row):
        supported=(row.currency=="INR" and row.unit=="paise_per_unit" and isinstance(row.value,int)) or \
                  (row.currency=="INR" and row.unit=="INR_per_unit" and isinstance(row.value,(int,Decimal))) or \
                  (row.currency=="INDEX" and row.unit=="index_points" and isinstance(row.value,(int,Decimal))) or \
                  (row.currency=="DATA" and isinstance(row.value,(int,Decimal)))
        if not supported or isinstance(row.value,bool) or row.value<=0:
            return False
        try:
            return isfinite(float(row.value))
        except (OverflowError,ValueError):
            return False

    @classmethod
    def _valid_price(cls,row,instruments):
        instrument=instruments.get(row.instrument_id)
        return instrument is not None and (row.currency,row.unit)==expected_currency_unit(instrument) and row.available_at is not None and cls._valid_numeric_price(row) and not row.quality_flags.intersection({QualityFlag.MISSING,QualityFlag.INVALID,QualityFlag.STALE,QualityFlag.DUPLICATE,QualityFlag.SOURCE_UNVERIFIED})

    @staticmethod
    def _marked_value_paise(row,quantity):
        if row.currency=="INR" and row.unit=="paise_per_unit" and isinstance(row.value,int):
            return row.value*quantity
        if row.currency=="INR" and row.unit=="INR_per_unit" and isinstance(row.value,(int,Decimal)):
            return Decimal(row.value)*100*quantity
        return None

    @classmethod
    def _require_asof(cls, rows, as_of):
        for row in rows:
            cls._aware(row.observed_at)
            if row.observed_at>as_of or row.available_at is None or row.available_at>as_of:
                raise ValueError("risk analytics received an observation not available by as_of")

    @staticmethod
    def _aware(value):
        if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")

    @staticmethod
    def _product(values):
        result=1.0
        for value in values: result*=1+value
        return result

    @staticmethod
    def _tail(losses, quantile):
        ordered=sorted(losses)
        index=max(0,min(len(ordered)-1,ceil(len(ordered)*quantile)-1))
        value=ordered[index]
        tail=[loss for loss in ordered if loss>=value]
        return value,mean(tail)

    @staticmethod
    def _metric(name,value,status,explanation,start,end,frequency,count,methodology,provenance,quality):
        if isinstance(value,float) and not isfinite(value):
            value=None
            status="unavailable"
            explanation=f"Unavailable: calculation produced a non-finite statistical result. {explanation}"
        return Metric(name,value,status,explanation,start,end,frequency,count,methodology,
                      tuple({"source":item} for item in provenance),tuple(item for item in quality if item))
