from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType

import pytest

from atlas.backtest import (BacktestAnalytics, BacktestAnalyticsConfig, LedgerEvent,
                            NAVResult)
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag

UTC = timezone.utc
BASE = date(2024, 1, 2)


def sessions(n):
    return tuple(BASE + timedelta(days=i) for i in range(n))


def navs(values, *, unavailable=()):
    rows = []
    for d, value in zip(sessions(len(values)), values):
        status = "UNAVAILABLE" if value is None or d in unavailable else "AVAILABLE"
        rows.append(NAVResult(status, d, 0, 0 if value is not None else None, 0,
                              value if status == "AVAILABLE" else None,
                              MappingProxyType({}), MappingProxyType({}) if value is not None else None,
                              ("fixture missing mark",) if status != "AVAILABLE" else ()))
    return tuple(rows)


def event(kind, d, *, amount=0, occurred_at=None, payload=None):
    occurred_at = occurred_at or datetime.combine(d, time(16), UTC)
    body = dict(payload or {})
    if kind == "CASH_FLOW":
        body["amount_paise"] = amount
    return LedgerEvent(1, f"{kind}:{d}:{amount}", kind, d, occurred_at,
                       MappingProxyType(body), "fixture.source", MappingProxyType({"fixture": "hand"}),
                       "0"*64, "1"*64)


def valuation_event(d):
    return event("VALUATION", d, payload={"bars": {}})


def analyzer(*, var=.95):
    return BacktestAnalytics(BacktestAnalyticsConfig(.04, .02, 252, var))


def calc(values, events=(), **kwargs):
    return analyzer(**kwargs).calculate(navs(values), events, calendar_sessions=sessions(len(values)),
        as_of=datetime.combine(sessions(len(values))[-1], time(23), UTC),
        total_return_eligibility="ELIGIBLE", **{k:v for k,v in kwargs.items() if k != "var"})


def test_daily_cumulative_cagr_and_reproducibility():
    result = calc([10_000, 11_000, 12_100])
    assert [x.value for x in result.daily_returns] == pytest.approx([.1, .1])
    assert result.metrics["cumulative_return"].value == pytest.approx(.21)
    assert result.metrics["time_weighted_return"].value == pytest.approx(.21)
    assert result.metrics["cagr"].value == pytest.approx(1.21 ** (365.25 / 2) - 1)
    assert result == calc([10_000, 11_000, 12_100])


def test_deposit_is_removed_from_twr_and_xirr_uses_investor_signs():
    ds = sessions(3)
    close = [datetime.combine(d, time(16), UTC) for d in ds]
    events = (valuation_event(ds[0]), valuation_event(ds[1]), valuation_event(ds[2]),
              event("CASH_FLOW", ds[1], amount=1_000_000, occurred_at=close[1]))
    rows = navs([1_000_000, 2_002_000, 2_006_004])
    result = analyzer().calculate(rows, events, calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), total_return_eligibility="ELIGIBLE")
    assert [x.value for x in result.daily_returns] == pytest.approx([.002, .002])
    assert result.metrics["time_weighted_return"].value == pytest.approx(1.002**2 - 1)
    # In daily terms the investor's terminal value is 0.2% above two equal-period investments.
    assert result.metrics["xirr"].value == pytest.approx(1.002 ** 365.25 - 1, rel=1e-8)


def test_withdrawal_sign_and_endpoint_flows_not_double_counted():
    ds = sessions(3)
    t = [datetime.combine(d, time(16), UTC) for d in ds]
    events = (valuation_event(ds[0]), valuation_event(ds[1]), valuation_event(ds[2]),
              event("CASH_FLOW", ds[0], amount=2_000_000, occurred_at=t[0]),
              event("CASH_FLOW", ds[1], amount=-1_000_000, occurred_at=t[1]),
              event("CASH_FLOW", ds[2], amount=5_000_000, occurred_at=t[2]))
    result = analyzer().calculate(navs([12_000_000, 11_001_200, 11_002_300]), events,
        calendar_sessions=ds, as_of=datetime.combine(ds[-1], time(23), UTC),
        total_return_eligibility="ELIGIBLE")
    assert result.daily_returns[0].external_flow_paise == -1_000_000
    assert result.daily_returns[1].external_flow_paise == 0  # terminal post-flow endpoint
    assert result.metrics["xirr"].status == "AVAILABLE"
    q = (1_000_000 + (1_000_000**2 + 4*12_000_000*11_002_300) ** .5) / (2*12_000_000)
    assert result.metrics["xirr"].value == pytest.approx(q**365.25 - 1, rel=1e-8)


def test_trade_and_dividend_events_are_not_external_client_flows_and_costs_are_reported():
    ds = sessions(2)
    events = (event("TRADE", ds[0], payload={"gross_notional_paise": 5_000, "fee_paise": 10, "slippage_paise": 3}),
              event("DIVIDEND_PAYMENT", ds[1], payload={"amount_paise": 100}))
    result = analyzer().calculate(navs([10_000, 10_100]), events, calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), total_return_eligibility="ELIGIBLE")
    assert result.daily_returns[0].external_flow_paise == 0
    assert result.metrics["total_transaction_costs_paise"].value == 13
    assert result.metrics["turnover_paise"].value == 5_000


def test_sharpe_sortino_zero_denominators_and_hand_calculated_sample():
    flat = calc([10_000, 11_000, 12_100])
    assert flat.metrics["annualized_volatility"].value == pytest.approx(0)
    assert flat.metrics["sharpe_ratio"].status == "UNAVAILABLE"
    mixed = calc([10_000, 11_000, 9_900])
    expected_sd = (0.02) ** .5  # sample variance of +10% and -10% is .02
    assert mixed.metrics["annualized_volatility"].value == pytest.approx(expected_sd * 252**.5)
    assert mixed.metrics["sharpe_ratio"].value == pytest.approx(((0 - .04/252) / expected_sd) * 252**.5)
    downside = (((.1 + .02/252)**2/2) ** .5) * 252**.5
    assert mixed.metrics["sortino_ratio"].value == pytest.approx((0*252-.02)/downside)


def test_drawdown_includes_opening_nav_and_duration():
    result = calc([100, 80, 90, 100])
    assert result.metrics["maximum_drawdown"].value == pytest.approx(.2)
    assert result.metrics["maximum_drawdown_duration_sessions"].value == 2


def test_historical_var_cvar_nearest_rank_fixture():
    # Daily returns +10%, -20%, +5%, -10%; losses sorted -10%, -5%, 10%, 20%.
    result = analyzer(var=.75).calculate(navs([10_000, 11_000, 8_800, 9_240, 8_316]), (),
        calendar_sessions=sessions(5), as_of=datetime.combine(sessions(5)[-1], time(23), UTC),
        total_return_eligibility="ELIGIBLE")
    assert result.metrics["historical_var"].value == pytest.approx(.1)
    assert result.metrics["historical_cvar"].value == pytest.approx(.15)


def observation(iid, d, value, *, avail=None, unknown=False, source="NIFTY", flags=frozenset(), currency="INDEX", unit="index_points"):
    observed = datetime.combine(d, time(16), UTC)
    available = None if unknown else avail or observed + timedelta(minutes=15)
    return MarketObservation(iid, observed, available,
        Decimal(str(value)), currency, unit, source, ObservationKind.HISTORICAL,
        {"raw_file_sha256": "a"*64, "provider": "fixture"}, flags)


def test_beta_tracking_error_ir_and_exact_date_benchmark_alignment():
    ds = sessions(4)
    values = [10_000, 11_000, 9_900, 10_890]
    obs = []
    for iid, prices in (("NIFTY:50:TRI", [100, 110, 99, 108.9]),
                        ("NIFTY:50:PR", [100, 105, 100, 105])):
        obs.extend(observation(iid, d, p) for d,p in zip(ds, prices))
    result = analyzer().calculate(navs(values), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), benchmark_observations=obs,
        total_return_eligibility="ELIGIBLE")
    assert result.metrics["benchmark_tri_return"].value == pytest.approx(.089)  # 1.10 * .90 * 1.10 - 1
    assert result.metrics["beta_tri"].value == pytest.approx(1)
    assert result.metrics["tracking_error_tri"].value == pytest.approx(0)
    assert result.metrics["information_ratio_tri"].status == "UNAVAILABLE"
    assert result.metrics["benchmark_pr_return"].value == pytest.approx(.05)
    assert result.metrics["beta_pr"].value != result.metrics["beta_tri"].value
    assert result.metrics["benchmark_tri_return"].benchmark_reference == "TRI:NIFTY:50:TRI"


def test_benchmark_unknown_future_duplicates_and_missing_dates_are_excluded_not_filled():
    ds = sessions(4)
    obs = [observation("NIFTY:50:TRI", ds[0], 100),
           observation("NIFTY:50:TRI", ds[1], 110, unknown=True),
           observation("NIFTY:50:TRI", ds[2], 120),
           observation("NIFTY:50:TRI", ds[3], 130, avail=datetime.combine(ds[3], time(23), UTC))]
    result = analyzer().calculate(navs([100, 110, 120, 130]), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[3], time(20), UTC), benchmark_observations=obs,
        total_return_eligibility="ELIGIBLE")
    assert result.metrics["benchmark_tri_return"].observation_count == 0
    assert result.metrics["benchmark_tri_return"].excluded_sessions


def test_missing_unavailable_nav_prevents_returns_without_interpolation():
    ds = sessions(3)
    result = analyzer().calculate((navs([100, None, 120])), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), total_return_eligibility="ELIGIBLE")
    assert result.daily_returns == ()
    assert result.metrics["time_weighted_return"].status == "UNAVAILABLE"
    assert "unavailable" in result.metrics["time_weighted_return"].reason
    sparse = (navs([100, 120])[0], NAVResult("AVAILABLE", ds[2], 0, 120, 0, 120,
        MappingProxyType({}), MappingProxyType({}), ()))
    gap = analyzer().calculate(sparse, (),
        calendar_sessions=ds, as_of=datetime.combine(ds[-1], time(23), UTC), total_return_eligibility="ELIGIBLE")
    assert gap.metrics["cumulative_return"].status == "UNAVAILABLE"


def test_incomplete_corporate_action_coverage_restricts_total_return_claim():
    ds = sessions(3)
    result = analyzer().calculate(navs([100, 110, 120]), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), benchmark_observations=[
            observation("NIFTY:50:PR", d, 100+i*10) for i,d in enumerate(ds)],
        total_return_eligibility="BLOCKED",
        eligibility_reasons=("dividend and split coverage incomplete",))
    for key in ("cumulative_return", "time_weighted_return", "xirr", "cagr", "benchmark_tri_return"):
        assert result.metrics[key].status == "RESTRICTED"
        assert "coverage incomplete" in result.metrics[key].reason
    assert result.metrics["benchmark_pr_return"].status == "AVAILABLE"


def test_benchmark_availability_is_point_in_time_and_pr_never_substitutes_for_tri():
    ds = sessions(3)
    pr = [observation("NIFTY:50:PR", d, 100+i*10) for i,d in enumerate(ds)]
    result = analyzer().calculate(navs([100, 110, 120]), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), benchmark_observations=pr,
        total_return_eligibility="ELIGIBLE")
    assert result.metrics["benchmark_tri_return"].status == "UNAVAILABLE"
    assert result.metrics["benchmark_pr_return"].status == "AVAILABLE"


def test_future_ledger_events_and_invalid_configs_rejected():
    d = sessions(1)[0]
    with pytest.raises(ValueError, match="after analytics as_of"):
        analyzer().calculate(navs([100]), (event("CASH_FLOW", d, amount=2,
            occurred_at=datetime.combine(d, time(23), UTC)),), calendar_sessions=(d,),
            as_of=datetime.combine(d, time(20), UTC))
    with pytest.raises(ValueError):
        BacktestAnalyticsConfig(float("nan"), 0, 252, .95)
    with pytest.raises(ValueError):
        BacktestAnalyticsConfig(0, 0, 252, 1)


def test_unknown_benchmark_availability_and_quality_flags_withheld():
    ds = sessions(3)
    rows = [observation("NIFTY:50:TRI", ds[0], 100),
            observation("NIFTY:50:TRI", ds[1], 110, flags=frozenset({QualityFlag.STALE})),
            observation("NIFTY:50:TRI", ds[2], 120, unknown=True)]
    result = analyzer().calculate(navs([100, 110, 120]), (), calendar_sessions=ds,
        as_of=datetime.combine(ds[-1], time(23), UTC), benchmark_observations=rows,
        total_return_eligibility="ELIGIBLE")
    assert result.metrics["benchmark_tri_return"].status == "UNAVAILABLE"
    assert result.metrics["benchmark_tri_return"].observation_count == 0
