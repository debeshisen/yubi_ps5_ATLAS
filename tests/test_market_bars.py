from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from atlas.backtest import BacktestConfig, BacktestResult, BacktestRun
from atlas.market_data import InMemoryMarketBarProvider, MarketObservation, OHLCBar
from atlas.market_data.store import InMemoryMarketDataStore
from atlas.models import ClientMandate, Instrument

IST = ZoneInfo("Asia/Kolkata")
D1 = date(2026, 12, 2)
D2 = date(2026, 12, 3)
D3 = date(2026, 12, 4)


def instrument():
    return Instrument("NSEEQ:TEST", "EQUITY", "INR", 1, "liquid", "Test Ltd", "Test", "test", "paise_per_unit")


def bar(*, session=D1, observed=None, available=None, **changes):
    values = dict(
        instrument_id="NSEEQ:TEST", session_date=session,
        open_paise=10_000, high_paise=11_000, low_paise=9_500, close_paise=10_500,
        volume=1_000, trades=10, deliverable_quantity=500,
        observed_at=observed or datetime.combine(session, time(15, 30), IST),
        available_at=available or datetime.combine(D2, time(9, 15), IST),
        currency="INR", unit="paise_per_unit", source="nse.securitywise.eod",
        provenance={"row": "1", "symbol": "TEST"}, raw_file_sha256="a" * 64,
    )
    values.update(changes)
    return OHLCBar(**values)


def provider(*bars, calendar=(D1, D2, D3)):
    return InMemoryMarketBarProvider(bars, {"NSEEQ:TEST": instrument()}, {"NSEEQ:TEST": calendar})


def test_point_in_time_requires_observation_and_availability_and_withholds_unknown():
    observed_future = bar(session=D3, observed=datetime(2026, 12, 4, 15, 30, tzinfo=IST),
                          available=datetime(2026, 12, 5, 9, 15, tzinfo=IST))
    availability_future = bar(session=D2, observed=datetime(2026, 12, 3, 15, 30, tzinfo=IST),
                              available=datetime(2026, 12, 3, 16, 1, tzinfo=IST))
    unknown_availability = bar(available_at=None)
    p = provider(bar(), observed_future, availability_future)
    assert p.bars(["NSEEQ:TEST"], as_of=datetime(2026, 12, 3, 16, 0, tzinfo=IST)) == (bar(),)
    assert provider(unknown_availability).bars(["NSEEQ:TEST"], as_of=datetime(2026, 12, 3, 16, 0, tzinfo=IST)) == ()


def test_naive_as_of_and_bar_timestamps_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        bar(observed=datetime(2026, 12, 2, 15, 30))
    with pytest.raises(ValueError, match="timezone-aware"):
        provider(bar()).bars(["NSEEQ:TEST"], as_of=datetime(2026, 12, 3, 16))


def test_duplicate_instrument_session_rejected():
    with pytest.raises(ValueError, match="DUPLICATE_SESSION"):
        provider(bar(), bar())


@pytest.mark.parametrize("changes", [
    {"high_paise": 9_000}, {"low_paise": 10_100}, {"open_paise": 0}, {"close_paise": 11_001},
])
def test_invalid_ohlc_rejected(changes):
    with pytest.raises(ValueError):
        bar(**changes)


@pytest.mark.parametrize("changes", [
    {"volume": -1}, {"trades": 1.5}, {"deliverable_quantity": 1_001}, {"volume": True},
])
def test_invalid_quantities_rejected(changes):
    with pytest.raises((ValueError, TypeError)):
        bar(**changes)


def test_unknown_instrument_and_calendar_mismatch_rejected():
    with pytest.raises(ValueError, match="UNKNOWN_INSTRUMENT"):
        InMemoryMarketBarProvider([bar(instrument_id="NSEEQ:OTHER")], {"NSEEQ:TEST": instrument()}, {"NSEEQ:TEST": (D1,)})
    with pytest.raises(ValueError, match="CALENDAR_MISMATCH"):
        provider(bar(), calendar=(D2, D3))
    with pytest.raises(KeyError, match="unknown market-bar instrument"):
        provider(bar()).bars(["NSEEQ:OTHER"], as_of=datetime(2026, 12, 3, 16, tzinfo=IST))


def test_integer_paise_close_adapts_to_existing_scalar_store_and_keeps_provenance():
    close = bar().to_observation()
    assert isinstance(close, MarketObservation)
    assert close.value == 10_500
    assert close.unit == "paise_per_unit"
    assert close.provenance["raw_file_sha256"] == "a" * 64
    store = InMemoryMarketDataStore([close], {"NSEEQ:TEST": instrument()})
    assert store.observations(["NSEEQ:TEST"], as_of=datetime(2026, 12, 3, 16, tzinfo=IST)) == (close,)


def test_retrieval_is_deterministic_and_sorted_by_session_then_instrument():
    p = provider(bar(session=D2, observed=datetime(2026, 12, 3, 15, 30, tzinfo=IST),
                     available=datetime(2026, 12, 4, 9, 15, tzinfo=IST)), bar())
    as_of = datetime(2026, 12, 4, 10, tzinfo=IST)
    assert p.bars(["NSEEQ:TEST"], as_of=as_of) == p.bars(["NSEEQ:TEST"], as_of=as_of)
    assert [item.session_date for item in p.bars(["NSEEQ:TEST"], as_of=as_of)] == [D1, D2]


def test_backtest_contracts_are_typed_and_do_not_execute():
    mandate = ClientMandate("C-1", 100_000, "preserve", "Conservative", 365, 0,
                            __import__("decimal").Decimal("0.3"), __import__("decimal").Decimal("0.2"),
                            __import__("decimal").Decimal("0.4"))
    config = BacktestConfig(D1, D2, ("NSEEQ:TEST",), (D1, D2))
    run = BacktestRun("run-1", mandate, config)
    result = BacktestResult(run.run_id, limitations=("No simulation engine in 7B.1",))
    assert result.status == "NOT_RUN" and result.sessions_evaluated == 0 and result.metrics == {}
    assert run.config.availability_assumption_version == "nse-eod-next-session-0915-ist-v1"
    assert config.decision_time.utcoffset() == timedelta(hours=5, minutes=30)
