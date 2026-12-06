from datetime import datetime, timezone
from decimal import Decimal

import pytest

from atlas.market_data.historical import (
    HistoricalFileProvider,
    import_amfi_nav,
    import_nifty_csv,
    import_nse_udiff,
    import_rbi_csv,
    import_trading_calendar,
)
from atlas.market_data.validation import validate_observations


UTC = timezone.utc
RETRIEVED = datetime(2026, 12, 5, 12, tzinfo=UTC)


def test_amfi_import_preserves_exact_nav_schema_provenance_and_pit(tmp_path):
    source=tmp_path/"nav.txt"
    source.write_text(
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
        "12345;INF000000001;-;Example Fund;Direct Plan;Growth Option;12.3456;04-Dec-2026\n"
        "12346;INF000000002;-;Future Fund;Direct Plan;Growth Option;10;06-Dec-2026\n",
        encoding="utf-8",
    )
    result=import_amfi_nav(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    assert result.observations_imported==1
    assert result.observations_excluded==1
    provider=HistoricalFileProvider(tmp_path/"data")
    assert provider.observations(("AMFI:12345",),as_of=datetime(2026,12,4,18,tzinfo=UTC))==()
    row=provider.observations(("AMFI:12345",),as_of=datetime(2026,12,5,19,tzinfo=UTC))[0]
    assert row.value==Decimal("12.3456")
    assert row.unit=="INR_per_unit" and row.kind.value=="historical"
    assert row.provenance["scheme_name"]=="Example Fund"
    with pytest.raises(KeyError): provider.observations(("AMFI:missing",),as_of=RETRIEVED)


def test_duplicate_amfi_session_records_are_all_excluded(tmp_path):
    source=tmp_path/"nav.txt"
    line="12345;INF000000001;-;Example Fund;Direct Plan;Growth Option;12.34;04-Dec-2026\n"
    source.write_text("Scheme Code; ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"+line+line)
    result=import_amfi_nav(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    assert result.observations_imported==0
    assert any(issue.code=="DUPLICATE_OBSERVATION" for issue in result.issues)


def test_nse_udiff_exact_paise_validation_and_explicit_calendar(tmp_path):
    source=tmp_path/"udiff.csv"
    source.write_text(
        "Sgmt,FinInstrmTp,TradDt,ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
        "CM,STK,2026-12-02,INE123A01016,EXAMPLE,EQ,10.25,11.00,10.00,10.25,900\n"
        "CM,STK,2026-12-04,INE123A01016,EXAMPLE,EQ,10.25,11.00,10.00,10.75,1000\n"
        "CM,STK,2026-12-06,INE123A01016,EXAMPLE,EQ,10.25,11.00,10.00,10.75,1000\n",
        encoding="utf-8",
    )
    calendar=tmp_path/"calendar.csv"
    calendar.write_text("session_date\n2026-12-02\n2026-12-03\n2026-12-04\n",encoding="utf-8")
    result=import_nse_udiff(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED,
                            expected_sessions=import_trading_calendar(calendar))
    assert result.observations_imported==2
    assert result.observations_excluded==2
    provider=HistoricalFileProvider(tmp_path/"data")
    row=max(provider.observations(("NSE:INE123A01016",),as_of=datetime(2026,12,5,12,tzinfo=UTC)),key=lambda value:value.observed_at)
    assert row.value==1075 and row.currency=="INR" and row.unit=="paise_per_unit"
    assert validate_observations((row,),provider.instruments).valid
    assert any(issue.code=="MISSING_TRADING_SESSION" for issue in result.issues)


def test_nifty_index_points_have_independent_unit_and_future_date_is_excluded(tmp_path):
    source=tmp_path/"nifty.csv"
    source.write_text(
        "Index Name,Index Date,Open,High,Low,Close\nNIFTY 50,2026-12-04,250,260,240,255.5\nNIFTY 50,2026-12-06,250,260,240,256\n",
        encoding="utf-8",
    )
    result=import_nifty_csv(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    provider=HistoricalFileProvider(tmp_path/"data")
    row=provider.observations(("NIFTY:50:PR",),as_of=datetime(2026,12,5,12,tzinfo=UTC))[0]
    assert row.value==Decimal("255.5")
    assert (row.currency,row.unit)==("INDEX","index_points")
    assert result.observations_excluded==1


def test_rbi_without_publication_timestamp_is_not_point_in_time_visible(tmp_path):
    source=tmp_path/"rbi.csv"
    source.write_text("date,value,unit\n2026-12-04,6.25,percent\n",encoding="utf-8")
    import_rbi_csv(source,series_id="policy_rate",unit="percent",frequency="irregular",data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    provider=HistoricalFileProvider(tmp_path/"data")
    assert provider.observations(("RBI:policy_rate",),as_of=datetime.max.replace(tzinfo=UTC))==()


def test_rbi_naive_publication_timestamp_is_rejected(tmp_path):
    source=tmp_path/"rbi.csv"
    source.write_text("date,value,published_at\n2026-12-04,6.25,2026-12-05T10:00:00\n",encoding="utf-8")
    result=import_rbi_csv(source,series_id="policy_rate",unit="percent",frequency="irregular",data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    assert result.observations_imported==0
    assert any("timezone offset" in issue.message for issue in result.issues)


def test_currency_unit_mismatch_is_detected(tmp_path):
    source=tmp_path/"nav.txt"
    source.write_text(
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
        "12345;INF000000001;-;Example Fund;Direct Plan;Growth Option;12.34;04-Dec-2026\n")
    import_amfi_nav(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    provider=HistoricalFileProvider(tmp_path/"data")
    row=provider.observations(("AMFI:12345",),as_of=datetime.max.replace(tzinfo=UTC))[0]
    from dataclasses import replace
    instruments=dict(provider.instruments)
    instruments["AMFI:12345"]=replace(instruments["AMFI:12345"],market_unit="different_unit")
    report=validate_observations((row,),instruments)
    assert any(issue.code=="CURRENCY_UNIT_MISMATCH" for issue in report.issues)


def test_manifest_hash_and_coverage_report_are_reproducible(tmp_path):
    source=tmp_path/"nav.txt"
    source.write_text(
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
        "12345;INF000000001;-;Example Fund;Direct Plan;Growth Option;12.34;04-Dec-2026\n")
    first=import_amfi_nav(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    second=import_amfi_nav(source,data_dir=tmp_path/"data",retrieved_at=RETRIEVED)
    assert first.sha256==second.sha256
    report=HistoricalFileProvider(tmp_path/"data").report()
    assert report["historical_records"]==1
    assert report["instruments"][0]["sessions"]==1
    assert not report["instruments"][0]["eligible_504_sessions"]


def test_report_measures_equity_benchmark_overlap_per_instrument(tmp_path):
    equity=tmp_path/"equity.csv"
    equity.write_text(
        "Sgmt,FinInstrmTp,TradDt,ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
        "CM,STK,2026-12-03,INE123A01016,EXAMPLE,EQ,10,11,9,10,100\n"
        "CM,STK,2026-12-04,INE123A01016,EXAMPLE,EQ,10,11,9,10.5,100\n")
    benchmark=tmp_path/"benchmark.csv"
    benchmark.write_text("Index Name,Index Date,Open,High,Low,Close\nNIFTY 50,2026-12-03,10,11,9,10\nNIFTY 50,2026-12-04,10,11,9,10.2\n")
    data=tmp_path/"data"
    import_nse_udiff(equity,data_dir=data,retrieved_at=RETRIEVED)
    import_nifty_csv(benchmark,data_dir=data,retrieved_at=RETRIEVED)
    report=HistoricalFileProvider(data).report()
    assert report["nifty_equity_overlap_sessions"]["NIFTY:50:PR"]["NSE:INE123A01016"]==2
    assert report["eligible_504_equity_benchmark_pairs"]==[]

