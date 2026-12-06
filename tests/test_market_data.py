from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from atlas.clients import instruments_from_settings
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.store import InMemoryMarketDataStore
from atlas.market_data.synthetic import SyntheticMarketDataProvider
from atlas.market_data.validation import validate_observations

UTC = timezone.utc
T0 = datetime(2025, 1, 2, 9, 0, tzinfo=UTC)


def observation(instrument_id="NSE_SYNTH_EQUITY_01", *, observed=T0, available=T0 + timedelta(hours=7), value=100_000, currency="INR", unit="paise_per_unit", kind=ObservationKind.HISTORICAL, source="test-source", flags=frozenset()):
    return MarketObservation(instrument_id, observed, available, value, currency, unit, source, kind,
                             {"retrieved_at": "2025-01-03T00:00:00+00:00", "record": "fixture"}, flags)


def test_observation_contract_rejects_float_and_naive_timestamp():
    with pytest.raises(TypeError, match="binary floats"):
        observation(value=1.25)
    with pytest.raises(ValueError, match="timezone-aware"):
        observation(observed=datetime(2025, 1, 2, 9, 0))
    with pytest.raises(ValueError, match="positive"):
        observation(value=0)


def test_duplicate_unknown_currency_unit_and_missing_session_report(settings):
    instruments = {item.instrument_id: item for item in instruments_from_settings(settings)}
    first = observation()
    duplicate = observation()
    wrong_units = observation("GOI_SYNTH_GSEC_01", unit="rupees")
    unknown = observation("NOT_CONFIGURED")
    missing = datetime(2025, 1, 3, 9, 0, tzinfo=UTC)
    report = validate_observations((first, duplicate, wrong_units, unknown), instruments,
                                   expected_sessions=(T0, missing))
    assert {issue.code for issue in report.issues} >= {"DUPLICATE", "UNKNOWN_INSTRUMENT", "CURRENCY_UNIT_MISMATCH"}
    assert ("NSE_SYNTH_EQUITY_01", missing) in report.missing_sessions
    assert not report.valid


def test_missing_and_stale_flags_are_reported(settings):
    instruments = {item.instrument_id: item for item in instruments_from_settings(settings)}
    row = observation(flags=frozenset({QualityFlag.MISSING, QualityFlag.STALE}))
    report = validate_observations((row,), instruments, as_of=T0 + timedelta(days=2), max_age=timedelta(days=1))
    assert [issue.code for issue in report.issues].count("MISSING_VALUE") == 1
    assert [issue.code for issue in report.issues].count("STALE") >= 2


def test_invalid_availability_and_future_observation_report(settings):
    instruments = {item.instrument_id: item for item in instruments_from_settings(settings)}
    bad = observation(available=T0 - timedelta(minutes=1))
    report = validate_observations((bad,), instruments)
    assert "INVALID_AVAILABILITY" in {issue.code for issue in report.issues}
    future = observation(observed=T0 + timedelta(days=1), available=T0 + timedelta(days=1, hours=7))
    report = validate_observations((future,), instruments, as_of=T0)
    assert {"FUTURE_OBSERVATION", "FUTURE_AVAILABILITY"} <= {issue.code for issue in report.issues}


def test_store_as_of_filters_observation_and_publication_time(settings):
    instruments = {item.instrument_id: item for item in instruments_from_settings(settings)}
    published = observation()
    not_yet_published = observation(observed=T0 + timedelta(hours=1), available=T0 + timedelta(hours=10))
    store = InMemoryMarketDataStore((published, not_yet_published), instruments)
    assert store.observations((published.instrument_id,), as_of=T0 + timedelta(hours=8)) == (published,)
    assert store.observations((published.instrument_id,), as_of=T0 + timedelta(hours=10)) == (published, not_yet_published)
    assert store.latest((published.instrument_id,), as_of=T0 + timedelta(hours=8))[0] == published
    with pytest.raises(ValueError, match="timezone-aware"):
        store.observations((published.instrument_id,), as_of=datetime(2025, 1, 2))
    with pytest.raises(KeyError, match="unknown instrument"):
        store.observations(("OTHER",), as_of=T0)


def test_store_rejects_lookahead_rows_and_duplicates(settings):
    instruments = {item.instrument_id: item for item in instruments_from_settings(settings)}
    future = observation(observed=T0 + timedelta(days=1), available=T0 + timedelta(days=1, hours=7))
    with pytest.raises(ValueError, match="invalid market data"):
        InMemoryMarketDataStore((future, observation("UNKNOWN")), instruments)
    with pytest.raises(ValueError, match="DUPLICATE"):
        InMemoryMarketDataStore((observation(), observation()), instruments)


def test_synthetic_provider_is_repeatable_and_seed_sensitive(settings):
    instruments = instruments_from_settings(settings)
    sessions = tuple(T0 + timedelta(days=i) for i in range(8))
    one = SyntheticMarketDataProvider(instruments, seed=123).generate(sessions)
    two = SyntheticMarketDataProvider(instruments, seed=123).generate(sessions)
    other = SyntheticMarketDataProvider(instruments, seed=124).generate(sessions)
    assert one == two
    assert one.observations != other.observations
    assert one.kind is ObservationKind.SYNTHETIC
    assert all(row.kind is ObservationKind.SYNTHETIC and QualityFlag.SYNTHETIC in row.quality_flags for row in one.observations)
    assert all(isinstance(row.value, int) and row.value > 0 for row in one.observations)
    assert one.metadata["historical"] == "false"


def test_synthetic_provider_supports_volatility_correlation_and_point_in_time(settings):
    instruments = instruments_from_settings(settings)[:2]
    ids = [item.instrument_id for item in instruments]
    sessions = tuple(T0 + timedelta(days=i) for i in range(12))
    provider = SyntheticMarketDataProvider(instruments, seed=88,
        annual_volatility={ids[0]: "0.3", ids[1]: "0.1"},
        correlation={(ids[0], ids[1]): "0.7"}, starting_price_paise={iid: 120_000 for iid in ids})
    series = provider.generate(sessions)
    cutoff = sessions[4] + timedelta(hours=8)
    visible = provider.observations(ids, as_of=cutoff)
    assert all(row.observed_at <= cutoff and row.available_at <= cutoff for row in visible)
    assert len(visible) == 10
    assert all(row.provenance["seed"] == "88" for row in series.observations)


def test_synthetic_rejects_invalid_parameters(settings):
    instrument = instruments_from_settings(settings)[0]
    with pytest.raises(TypeError):
        SyntheticMarketDataProvider((instrument,), seed=1, annual_volatility={instrument.instrument_id: 0.2})
    with pytest.raises(ValueError, match="correlation"):
        SyntheticMarketDataProvider((instrument,), seed=1, correlation={(instrument.instrument_id, instrument.instrument_id): "0.5"}).generate((T0,))
