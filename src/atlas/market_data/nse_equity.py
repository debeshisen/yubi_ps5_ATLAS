"""Auditable validator and importer for NSE security-wise EOD CSV files.

Raw closes remain unadjusted. Corporate actions are kept in a separate ledger;
consumers must use either raw prices plus share/cash events, never both an
adjusted close and the same action event.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from atlas.market_data.historical import _commit_import, _datetime_for_session, _parse_date, ImportIssue, IST
from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.models import Instrument

SYMBOLS = ("RELIANCE", "TCS", "HDFCBANK", "ITC", "LT", "BHARTIARTL", "MARUTI", "SUNPHARMA", "ICICIBANK", "INFY", "PAYTM")
PREFIX = "05-12-2023-TO-04-12-2026-"
SUFFIX = "-ALL-N.csv"
NIFTY_PR = ("nifty50_pr_2023_2024.csv", "nifty50_pr_2024_2025.csv", "nifty50_pr_2025_2026.csv")
NIFTY_TRI = ("nifty50_tri_2023_2024.csv", "nifty50_tri_2024_2025.csv", "nifty50_tri_2025_2026.csv")
EXPECTED_HEADERS = ("Symbol", "Series", "Date", "Prev Close", "Open Price", "High Price", "Low Price", "Last Price", "Close Price", "Average Price", "Total Traded Quantity", "Turnover ₹", "No. of Trades", "Deliverable Qty", "% Dly Qt to Traded Qty")
IST = ZoneInfo("Asia/Kolkata")


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.strip().lower())


def _decimal(value: str, label: str) -> Decimal:
    try:
        result = Decimal(value.strip().replace(",", ""))
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"invalid {label}: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"non-finite {label}")
    return result


def _calendar(path: Path) -> set[date]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError(f"empty benchmark CSV: {path.name}")
        date_key = next((h for h in reader.fieldnames if _key(h) in {"indexdate", "date"}), None)
        if date_key is None:
            raise ValueError(f"unsupported Nifty schema in {path.name}: Index Date missing")
        return {_parse_date(row[date_key]) for row in reader if row.get(date_key, "").strip()}


def benchmark_calendars(directory: str | Path) -> dict[str, set[date]]:
    root = Path(directory)
    missing = [name for name in (*NIFTY_PR, *NIFTY_TRI) if not (root / name).is_file()]
    if missing:
        raise FileNotFoundError("missing Nifty files: " + ", ".join(missing))
    return {
        "PR": set().union(*(_calendar(root / name) for name in NIFTY_PR)),
        "TRI": set().union(*(_calendar(root / name) for name in NIFTY_TRI)),
    }


def validate_nse_equity_directory(directory: str | Path) -> dict:
    """Validate the exact requested 11 files and compare each EQ calendar to PR/TRI."""
    root = Path(directory)
    missing = [symbol for symbol in SYMBOLS if not (root / f"{PREFIX}{symbol}{SUFFIX}").is_file()]
    if missing:
        raise FileNotFoundError("missing requested NSE equity files: " + ", ".join(missing))
    calendars = benchmark_calendars(root)
    report = {"schema_version": 1, "source_directory": str(root), "symbols": {}, "benchmark_sessions": {k: len(v) for k, v in calendars.items()}}
    required = {_key(name) for name in EXPECTED_HEADERS}
    for symbol in SYMBOLS:
        path = root / f"{PREFIX}{symbol}{SUFFIX}"
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or {_key(h) for h in reader.fieldnames} != required:
                raise ValueError(f"{path.name}: schema mismatch; expected {EXPECTED_HEADERS}")
            rows = list(reader)
        series_counts: dict[str, int] = {}
        eq_rows = []
        for row_number, row in enumerate(rows, 2):
            series = row[next(k for k in row if _key(k) == "series")].strip().upper()
            row_symbol = row[next(k for k in row if _key(k) == "symbol")].strip().upper()
            if row_symbol != symbol:
                raise ValueError(f"{path.name}:{row_number}: symbol {row_symbol!r} does not match filename")
            series_counts[series] = series_counts.get(series, 0) + 1
            if series == "EQ":
                eq_rows.append((row_number, row))
        dates: list[date] = []
        duplicate_dates: list[str] = []
        invalid_rows: list[dict] = []
        delivery_warnings: list[dict] = []
        null_cells: dict[str, int] = {}
        previous_close: Decimal | None = None
        large_moves: list[dict] = []
        values = {}
        header_by_key = {_key(k): k for k in rows[0]} if rows else {}
        for row_number, row in eq_rows:
            try:
                d = _parse_date(row[header_by_key["date"]]); dates.append(d)
                if not date(2023, 12, 5) <= d <= date(2026, 12, 4): raise ValueError("date outside requested 05-Dec-2023 to 04-Dec-2026 range")
                for field, source_field in header_by_key.items():
                    if not str(row.get(source_field, "")).strip(): null_cells[field] = null_cells.get(field, 0) + 1
                numbers = {k: _decimal(row[header_by_key[k]], k) for k in (
                    "prevclose", "openprice", "highprice", "lowprice", "lastprice", "closeprice", "averageprice",
                    "totaltradedquantity", "turnover", "nooftrades", "deliverableqty", "dlyqttotradedqty")}
                for key in ("prevclose", "openprice", "highprice", "lowprice", "lastprice", "closeprice", "averageprice"):
                    if numbers[key] <= 0: raise ValueError(f"{key} must be positive")
                    if numbers[key] * 100 != (numbers[key] * 100).to_integral_value(): raise ValueError(f"{key} exceeds paise precision")
                if numbers["turnover"] * 100 != (numbers["turnover"] * 100).to_integral_value(): raise ValueError("turnover exceeds paise precision")
                if not (numbers["lowprice"] <= numbers["openprice"] <= numbers["highprice"] and numbers["lowprice"] <= numbers["closeprice"] <= numbers["highprice"] and numbers["lowprice"] <= numbers["lastprice"] <= numbers["highprice"]):
                    raise ValueError("OHLC/last price outside low-high bounds")
                if numbers["highprice"] < numbers["lowprice"]: raise ValueError("high below low")
                if not (numbers["lowprice"] <= numbers["averageprice"] <= numbers["highprice"]): raise ValueError("average price outside low-high bounds")
                for key in ("totaltradedquantity", "nooftrades", "deliverableqty"):
                    if numbers[key] < 0 or numbers[key] != numbers[key].to_integral_value(): raise ValueError(f"{key} must be a nonnegative integer")
                if numbers["turnover"] < 0: raise ValueError("turnover must be nonnegative")
                if numbers["deliverableqty"] > numbers["totaltradedquantity"]: raise ValueError("deliverable quantity exceeds traded quantity")
                if not Decimal(0) <= numbers["dlyqttotradedqty"] <= Decimal(100): raise ValueError("deliverable percentage outside 0..100")
                calc = (numbers["deliverableqty"] * 100 / numbers["totaltradedquantity"]) if numbers["totaltradedquantity"] else Decimal(0)
                if abs(calc - numbers["dlyqttotradedqty"]) > Decimal("0.02"):
                    delivery_warnings.append({"date": d.isoformat(), "reported_percent": str(numbers["dlyqttotradedqty"]), "calculated_percent": str(calc.quantize(Decimal("0.0001")))})
                if previous_close is not None and abs(numbers["closeprice"] / previous_close - 1) > Decimal("0.15"):
                    large_moves.append({"date": d.isoformat(), "previous_close": str(previous_close), "close": str(numbers["closeprice"]), "change_percent": str(((numbers["closeprice"] / previous_close - 1) * 100).quantize(Decimal("0.01")))})
                previous_close = numbers["closeprice"]
                values[d] = numbers
            except (ValueError, KeyError, InvalidOperation) as exc:
                invalid_rows.append({"row": row_number, "date": row.get(header_by_key.get("date", "")), "error": str(exc)})
        duplicates = sorted({d.isoformat() for d in dates if dates.count(d) > 1})
        actual = set(dates)
        missing_pr = sorted(d.isoformat() for d in calendars["PR"] - actual)
        missing_tri = sorted(d.isoformat() for d in calendars["TRI"] - actual)
        extra_pr = sorted(d.isoformat() for d in actual - calendars["PR"])
        extra_tri = sorted(d.isoformat() for d in actual - calendars["TRI"])
        report["symbols"][symbol] = {
            "source_file": path.name, "sha256": digest, "size_bytes": len(raw), "encoding": "utf-8-sig",
            "schema": list(reader.fieldnames or ()),
            "source_rows": len(rows), "series_counts": series_counts, "eq_rows": len(eq_rows),
            "eq_null_cells_by_field": null_cells,
            "non_eq_rows_excluded": len(rows)-len(eq_rows), "eq_unique_dates": len(actual),
            "date_start": min(actual).isoformat() if actual else None, "date_end": max(actual).isoformat() if actual else None,
            "duplicate_dates": duplicates, "invalid_eq_rows": invalid_rows,
            "nifty_pr_overlap_sessions": len(actual & calendars["PR"]), "nifty_pr_missing": missing_pr, "nifty_pr_extra": extra_pr,
            "nifty_tri_overlap_sessions": len(actual & calendars["TRI"]), "nifty_tri_missing": missing_tri, "nifty_tri_extra": extra_tri,
            "deliverable_percentage_warnings": delivery_warnings, "large_adjacent_moves_over_15pct": large_moves,
            "validation_passed": not duplicates and not invalid_rows and not missing_pr and not missing_tri and not extra_pr and not extra_tri,
        }
    report["all_passed"] = all(item["validation_passed"] for item in report["symbols"].values())
    return report


def write_quality_report(report: dict, path: str | Path) -> Path:
    target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


def import_nse_equity_directory(directory: str | Path, *, data_dir: str | Path = "data") -> list:
    """Import raw EQ records to existing provider format; never adjust prices."""
    root = Path(directory); reports = validate_nse_equity_directory(root)
    if not reports["all_passed"]: raise ValueError("NSE security-wise validation failed; see quality report before import")
    pr = benchmark_calendars(root)["PR"]
    sessions = sorted(pr)
    next_session = {sessions[i]: sessions[i+1] for i in range(len(sessions)-1)}
    results = []
    for symbol, details in reports["symbols"].items():
        path = root / details["source_file"]
        raw_hash = details["sha256"]
        instruments = {}
        observations = []
        issues = []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            for row_number, row in enumerate(reader, 2):
                series = row[next(k for k in row if _key(k) == "series")].strip().upper()
                if series != "EQ":
                    issues.append(ImportIssue("NON_EQ_SERIES_EXCLUDED", f"security-wise series {series!r} excluded; only EQ rows are imported", path.name, row_number, f"NSEEQ:{symbol}"))
                    continue
                session = _parse_date(row[next(k for k in row if _key(k) == "date")])
                iid = f"NSEEQ:{symbol}"
                instrument = Instrument(iid, "EQUITY", "INR", 1, "liquid", symbol, "equity", f"NSE security-wise symbol={symbol}; source file={path.name}", "paise_per_unit")
                instruments[iid] = instrument
                headers = {_key(k): k for k in row}
                close_value = _decimal(row[headers["closeprice"]], "close price") * 100
                if close_value != close_value.to_integral_value(): raise ValueError(f"{path.name}:{row_number}: close exceeds paise precision")
                close_paise = int(close_value)
                observed = _datetime_for_session(session, 15, 30)
                available = _datetime_for_session(next_session[session], 9, 15) if session in next_session else None
                provenance = {"source_file": path.name, "sha256": raw_hash, "source_row": str(row_number), "symbol": symbol,
                    "series": "EQ", "raw_close_rupees": row[headers["closeprice"]].strip(),
                    "ohlc_rupees": json.dumps({field: row[headers[field]].strip() for field in ("openprice", "highprice", "lowprice", "closeprice")}, sort_keys=True),
                    "volume": row[headers["totaltradedquantity"]].strip(), "trades": row[headers["nooftrades"]].strip(),
                    "deliverable_qty": row[headers["deliverableqty"]].strip(), "deliverable_percent_reported": row[headers["dlyqttotradedqty"]].strip(),
                    "availability_basis": "conservative next supplied Nifty session 09:15 IST; source file has no row publication timestamp; final session withheld pending next session"}
                observations.append(MarketObservation(iid, observed, available, close_paise, "INR", "paise_per_unit", "nse.securitywise.eod", ObservationKind.HISTORICAL, provenance, frozenset({QualityFlag.VERIFIED})))
        results.append(_commit_import("nse", path, data_dir, observations, instruments, issues,
            source_url="https://www.nseindia.com/all-reports",
            license_note="Locally supplied NSE security-wise EOD data. Subscription, permitted use and redistribution rights must be confirmed; no redistribution is assumed.",
            metadata={"series_id": f"securitywise-{symbol}", "schema": "NSE security-wise 15-column CSV", "price_unit": "integer paise per share", "return_adjustment_status": "unadjusted; corporate actions separate", "source_series_counts": json.dumps(details["series_counts"], sort_keys=True), "non_eq_rows_excluded": str(details["non_eq_rows_excluded"]) }))
    return results

