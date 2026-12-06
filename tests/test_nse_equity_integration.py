from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from atlas.market_data.corporate_actions import CorporateAction, actions_known_as_of, historical_share_price_factor, load_actions
from atlas.market_data.historical import HistoricalFileProvider, import_nifty_csv
from atlas.market_data.nse_equity import (
    NIFTY_PR, NIFTY_TRI, PREFIX, SYMBOLS, SUFFIX,
    import_nse_equity_directory, validate_nse_equity_directory,
)


def _fixture_dir(root, symbols=SYMBOLS, bad_close=False):
    root.mkdir(parents=True, exist_ok=True)
    pr = '"Index Name","Date","Open","High","Low","Close"\n"NIFTY 50","04 Dec 2024","100","101","99","100"\n'
    tri = '"IndexName","Date","Total Returns Index","Net Total Return Index"\n"NIFTY 50","04 Dec 2024","200","190"\n'
    for name in NIFTY_PR: (root/name).write_text(pr, encoding="utf-8")
    for name in NIFTY_TRI: (root/name).write_text(tri, encoding="utf-8")
    header = '"Symbol  ","Series  ","Date  ","Prev Close  ","Open Price  ","High Price  ","Low Price  ","Last Price  ","Close Price  ","Average Price ","Total Traded Quantity  ","Turnover ₹  ","No. of Trades  ","Deliverable Qty  ","% Dly Qt to Traded Qty  "\n'
    for symbol in symbols:
        close = "0" if bad_close and symbol == "RELIANCE" else "100.00"
        row = f'"{symbol}","EQ","04-Dec-2024","99","100","101","98","100","{close}","100","1000","100,000","10","500","50"\n'
        (root/f"{PREFIX}{symbol}{SUFFIX}").write_text(header + row, encoding="utf-8-sig")
    return root


def test_validates_independent_symbols_schema_and_calendar(tmp_path):
    report = validate_nse_equity_directory(_fixture_dir(tmp_path/"raw"))
    assert report["all_passed"]
    assert report["benchmark_sessions"] == {"PR": 1, "TRI": 1}
    assert len(report["symbols"]) == 11
    assert all(row["eq_rows"] == 1 and row["nifty_pr_overlap_sessions"] == 1 for row in report["symbols"].values())


def test_reports_exact_missing_symbol_file(tmp_path):
    root = _fixture_dir(tmp_path/"raw", symbols=SYMBOLS[:-1])
    with pytest.raises(FileNotFoundError, match="PAYTM"):
        validate_nse_equity_directory(root)


def test_invalid_price_blocks_import_and_raw_files_unchanged(tmp_path):
    root = _fixture_dir(tmp_path/"raw", bad_close=True)
    original = (root/f"{PREFIX}RELIANCE{SUFFIX}").read_bytes()
    report = validate_nse_equity_directory(root)
    assert not report["all_passed"]
    assert "positive" in report["symbols"]["RELIANCE"]["invalid_eq_rows"][0]["error"]
    with pytest.raises(ValueError, match="validation failed"):
        import_nse_equity_directory(root, data_dir=tmp_path/"data")
    assert (root/f"{PREFIX}RELIANCE{SUFFIX}").read_bytes() == original


def test_imports_only_eq_prices_as_integer_paise_and_withholds_last_session(tmp_path):
    root = _fixture_dir(tmp_path/"raw")
    import_nifty_csv(root/NIFTY_PR[0], return_type="price_return", data_dir=tmp_path/"data")
    import_nifty_csv(root/NIFTY_TRI[0], return_type="total_return", data_dir=tmp_path/"data")
    results = import_nse_equity_directory(root, data_dir=tmp_path/"data")
    assert len(results) == 11
    provider = HistoricalFileProvider(tmp_path/"data")
    imported = next((tmp_path/"data"/"processed"/"equities").glob("securitywise-RELIANCE.jsonl"))
    item = json.loads(imported.read_text(encoding="utf-8").splitlines()[0])["observation"]
    assert int(item["value"]) == 10_000 and item["unit"] == "paise_per_unit"
    assert item["available_at"] is None  # no verified next exchange session in the one-row fixture
    assert item["provenance"]["series"] == "EQ"
    manifest = json.loads((tmp_path/"data"/results[0].manifest_file).read_text(encoding="utf-8"))
    assert manifest["processed_sha256"] == hashlib.sha256(imported.read_bytes()).hexdigest()
    assert provider.report()["nse_universe_instruments"] == 11
    assert provider.report()["nifty_equity_overlap_sessions"]["NIFTY:50:PR"]["NSEEQ:RELIANCE"] == 1
    assert provider.report()["nifty_equity_overlap_sessions"]["NIFTY:50:TRI"]["NSEEQ:RELIANCE"] == 1


def test_corporate_action_factors_are_point_in_time_and_demerger_is_not_price_adjusted():
    path = "data/corporate_actions/nse_verified_actions.json"
    actions = load_actions(path)
    before_publication = datetime(2024, 10, 18, 12, tzinfo=timezone.utc)
    after_publication = datetime(2024, 10, 19, 12, tzinfo=timezone.utc)
    before_effective = datetime(2024, 10, 27, 12, tzinfo=timezone.utc)
    after_effective = datetime(2024, 10, 28, 12, tzinfo=timezone.utc)
    assert historical_share_price_factor(actions, "NSEEQ:RELIANCE", date(2024, 10, 25), before_publication) == Decimal(1)
    assert historical_share_price_factor(actions, "NSEEQ:RELIANCE", date(2024, 10, 25), after_publication) == Decimal(1)
    assert historical_share_price_factor(actions, "NSEEQ:RELIANCE", date(2024, 10, 25), before_effective) == Decimal(1)
    assert historical_share_price_factor(actions, "NSEEQ:RELIANCE", date(2024, 10, 25), after_effective) == Decimal("0.5")
    known = actions_known_as_of(actions, datetime(2025, 1, 1, tzinfo=timezone.utc))
    itc = next(row for row in known if row.instrument_id == "NSEEQ:ITC")
    assert itc.action_type == "DEMERGER" and itc.child_instrument_id == "NSEEQ:ITCHOTELS"
    assert itc.record_date == date(2025, 1, 6) and itc.payment_date == date(2025, 1, 11)
    infy_dividend = next(row for row in actions if row.instrument_id == "NSEEQ:INFY" and row.action_type == "DIVIDEND")
    assert infy_dividend.cash_per_share_paise == 2500 and infy_dividend.payment_date == date(2026, 6, 25)
    assert historical_share_price_factor(actions, "NSEEQ:ITC", date(2024, 12, 31), datetime(2025, 1, 1, tzinfo=timezone.utc)) == Decimal(1)
    split = CorporateAction("NSEEQ:EXAMPLE", "SPLIT", date(2025, 1, 2), datetime(2024, 12, 1, tzinfo=timezone.utc), 2, 1, None,
        "https://example.com/split", "test event")
    assert historical_share_price_factor((split,), "NSEEQ:EXAMPLE", date(2024, 12, 30), datetime(2025, 1, 2, tzinfo=timezone.utc)) == Decimal("0.5")


def test_corporate_action_import_rejects_naive_timestamp_and_preserves_provenance(tmp_path):
    from atlas.market_data.corporate_actions import import_action_csv, load_actions
    source = tmp_path/"events.csv"
    source.write_text(
        "instrument_id,action_type,effective_date,available_at,ratio_new,ratio_old,cash_per_share_paise,source_url,source_note,child_instrument_id,record_date,payment_date\n"
        "NSEEQ:TCS,DIVIDEND,2025-06-01,2025-05-20T10:00:00+05:30,,,500,https://example.com/event,verified filing,,2025-06-02,2025-06-10\n",
        encoding="utf-8")
    destination = import_action_csv(source, tmp_path/"ledger.json")
    event = load_actions(destination)[0]
    assert event.cash_per_share_paise == 500 and event.source_url == "https://example.com/event"
    assert event.record_date == date(2025, 6, 2) and event.payment_date == date(2025, 6, 10)
    ledger = json.loads(destination.read_text(encoding="utf-8"))
    assert ledger["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    source.write_text(source.read_text().replace("2025-05-20T10:00:00+05:30", "2025-05-20T10:00:00"))
    with pytest.raises(ValueError, match="timezone-aware"):
        import_action_csv(source, tmp_path/"bad.json")


def test_corporate_action_import_rejects_naive_timestamp_and_preserves_provenance(tmp_path):
    from atlas.market_data.corporate_actions import import_action_csv, load_actions
    source = tmp_path/"events.csv"
    source.write_text(
        "instrument_id,action_type,effective_date,available_at,ratio_new,ratio_old,cash_per_share_paise,source_url,source_note,child_instrument_id\n"
        "NSEEQ:TCS,DIVIDEND,2025-06-01,2025-05-20T10:00:00+05:30,,,500,https://example.com/event,verified filing,\n",
        encoding="utf-8")
    destination = import_action_csv(source, tmp_path/"ledger.json")
    event = load_actions(destination)[0]
    assert event.cash_per_share_paise == 500 and event.source_url == "https://example.com/event"
    source.write_text(source.read_text().replace("2025-05-20T10:00:00+05:30", "2025-05-20T10:00:00"))
    with pytest.raises(ValueError, match="timezone-aware"):
        import_action_csv(source, tmp_path/"bad.json")

