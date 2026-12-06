"""Import licensed Indian historical files without fabricating or repairing records.

The importers use the standard library and retain raw files, hashes, schema/provenance,
validation exclusions and normalized JSONL separately. Prices are stored as integer
paise for NSE equities, exact Decimal INR per unit for AMFI NAV, index points for Nifty,
and source-native Decimal units for explicitly configured RBI series.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo
import zipfile

from atlas.market_data.models import MarketObservation, ObservationKind, QualityFlag
from atlas.market_data.provider import MarketDataProvider
from atlas.models import Instrument

IST=ZoneInfo("Asia/Kolkata")
UTC=timezone.utc
SOURCES={
    "nse":"https://www.nseindia.com/all-reports",
    "nifty":"https://www.niftyindices.com/reports/historical-data",
    "amfi":"https://www.amfiindia.com/net-asset-value/nav-download",
    "rbi":"https://data.rbi.org.in/",
}


@dataclass(frozen=True)
class ImportIssue:
    code: str
    message: str
    source_file: str
    row_number: int | None = None
    instrument_id: str | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class HistoricalImportResult:
    dataset: str
    raw_file: str
    processed_file: str
    manifest_file: str
    observations_imported: int
    observations_excluded: int
    instruments: Mapping[str, Instrument]
    issues: tuple[ImportIssue,...]
    sha256: str


def _aware(value: datetime, label: str) -> None:
    if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")


def _timestamp(value: str) -> datetime:
    text=value.strip()
    try:
        parsed=datetime.fromisoformat(text.replace("Z","+00:00"))
    except ValueError:
        raise ValueError(f"availability timestamp must include a timezone offset: {value!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"availability timestamp must include a timezone offset: {value!r}")
    return parsed


def _parse_date(value: str) -> date:
    text=value.strip()
    for pattern in ("%Y-%m-%d","%d-%b-%Y","%d %b %Y","%d-%B-%Y","%d %B %Y","%d/%m/%Y","%d-%m-%Y","%Y%m%d"):
        try:return datetime.strptime(text,pattern).date()
        except ValueError:pass
    raise ValueError(f"unsupported date format: {value!r}")


def _decimal(value: str, label: str) -> Decimal:
    try: result=Decimal(value.strip().replace(",",""))
    except (InvalidOperation,AttributeError) as exc:raise ValueError(f"invalid {label}: {value!r}") from exc
    if not result.is_finite():raise ValueError(f"non-finite {label}")
    return result


def _headers(row: Mapping[str,str]) -> dict[str,str]:
    return {re.sub(r"[^a-z0-9]","",str(key).strip().lower()):key for key in row if key is not None}


def _field(row: Mapping[str,str], headers: Mapping[str,str], *names: str, required=True, default="") -> str:
    for name in names:
        key=headers.get(re.sub(r"[^a-z0-9]","",name.lower()))
        if key is not None:
            value=row.get(key)
            if value is not None and str(value).strip():return str(value).strip()
    if required:raise ValueError(f"required source field missing: {names[0]}")
    return default


def _read_csv_members(path: Path):
    if path.suffix.lower()==".zip":
        with zipfile.ZipFile(path) as archive:
            members=[name for name in archive.namelist() if name.lower().endswith(".csv") and not name.startswith("__MACOSX/")]
            if len(members)!=1:raise ValueError(f"expected one CSV in UDiFF ZIP, found {len(members)}")
            text=archive.read(members[0]).decode("utf-8-sig")
            return members[0],text
    return path.name,path.read_text(encoding="utf-8-sig")


def _raw_copy(source: Path, raw_dir: Path, sha: str) -> Path:
    raw_dir.mkdir(parents=True,exist_ok=True)
    if source.resolve().parent==raw_dir.resolve():return source
    target=raw_dir/source.name
    if target.exists():
        existing=hashlib.sha256(target.read_bytes()).hexdigest()
        if existing==sha:return target
        target=raw_dir/f"{source.stem}-{sha[:12]}{source.suffix}"
        if target.exists():return target
    shutil.copy2(source,target)
    return target


def _obs_record(row: MarketObservation, instrument: Instrument) -> dict:
    return {"observation":{"instrument_id":row.instrument_id,"observed_at":row.observed_at.isoformat(),
        "available_at":row.available_at.isoformat() if row.available_at else None,
        "value":str(row.value),"value_type":"decimal" if isinstance(row.value,Decimal) else "integer",
        "currency":row.currency,"unit":row.unit,"source":row.source,"kind":row.kind.value,
        "provenance":dict(row.provenance),"quality_flags":sorted(flag.value for flag in row.quality_flags)},
        "instrument":{"instrument_id":instrument.instrument_id,"asset_class":instrument.asset_class,
        "currency":instrument.currency,"lot_size":instrument.lot_size,"liquidity_class":instrument.liquidity_class,
        "issuer":instrument.issuer,"sector":instrument.sector,"provenance":instrument.provenance,
        "market_unit":instrument.market_unit}}


def _record_observation(record: Mapping) -> MarketObservation:
    raw=record["observation"]
    value=Decimal(raw["value"]) if raw["value_type"]=="decimal" else int(raw["value"])
    available=datetime.fromisoformat(raw["available_at"]) if raw["available_at"] else None
    return MarketObservation(raw["instrument_id"],datetime.fromisoformat(raw["observed_at"]),available,value,
        raw["currency"],raw["unit"],raw["source"],ObservationKind(raw["kind"]),raw["provenance"],
        frozenset(QualityFlag(flag) for flag in raw["quality_flags"]))


def _record_instrument(record: Mapping) -> Instrument:
    raw=record["instrument"]
    return Instrument(raw["instrument_id"],raw["asset_class"],raw["currency"],raw["lot_size"],
        raw["liquidity_class"],raw["issuer"],raw["sector"],raw["provenance"],raw.get("market_unit",""))


def _commit_import(dataset: str,source_path: str|Path,data_dir: str|Path,observations: Sequence[MarketObservation],
                   instruments: Mapping[str,Instrument],issues: Sequence[ImportIssue],*,source_url: str,
                   license_note: str,retrieved_at: datetime|None=None,metadata: Mapping[str,str]|None=None) -> HistoricalImportResult:
    source=Path(source_path).resolve(); root=Path(data_dir).resolve()
    if not source.is_file():raise FileNotFoundError(f"historical source file does not exist: {source}")
    retrieved_at=retrieved_at or datetime.fromtimestamp(source.stat().st_mtime,UTC)
    _aware(retrieved_at,"retrieved_at")
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    raw_path=_raw_copy(source,root/"raw"/dataset,digest)
    bucket={"nse":"equities","nifty":"benchmarks","amfi":"mutual_funds","rbi":"macro"}[dataset]
    key=(metadata or {}).get("series_id", "history")
    safe_key=re.sub(r"[^A-Za-z0-9_.-]+","_",key)
    processed=root/"processed"/bucket/f"{safe_key}.jsonl"
    processed.parent.mkdir(parents=True,exist_ok=True)
    final:dict[tuple[str,datetime,str],tuple[MarketObservation,Instrument]]={}
    if processed.exists():
        for line_no,line in enumerate(processed.read_text(encoding="utf-8").splitlines(),1):
            if not line.strip():continue
            prior=json.loads(line); old=_record_observation(prior); inst=_record_instrument(prior)
            final[(old.instrument_id,old.observed_at,old.unit)]=(old,inst)
    # Duplicate instrument/session observations in one input are not silently chosen.
    grouped={}
    for row in observations:grouped.setdefault((row.instrument_id,row.observed_at,row.unit),[]).append(row)
    accepted=[]
    clean_issues=list(issues)
    for identity,rows in grouped.items():
        if len(rows)>1:
            clean_issues.extend(ImportIssue("DUPLICATE_OBSERVATION","duplicate instrument/date rows excluded",source.name,None,identity[0],identity[1].isoformat()) for _ in rows)
            continue
        accepted.append(rows[0])
    instruments_used={row.instrument_id:instruments[row.instrument_id] for row in accepted if row.instrument_id in instruments}
    accepted=[row for row in accepted if row.instrument_id in instruments]
    for row in accepted:
        identity=(row.instrument_id,row.observed_at,row.unit)
        previous=final.get(identity)
        if previous:
            old=previous[0]
            if (old.value,old.currency,old.unit)==(row.value,row.currency,row.unit):
                continue  # idempotent re-import of the same observation
            clean_issues.append(ImportIssue("CONFLICTING_DUPLICATE","new import conflicts with an already processed instrument/date row",source.name,None,row.instrument_id,row.observed_at.isoformat()))
            continue
        final[identity]=(row,instruments_used[row.instrument_id])
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",newline="",delete=False,dir=processed.parent,suffix=".tmp") as temp:
        for row,inst in sorted(final.values(),key=lambda pair:(pair[0].observed_at,pair[0].instrument_id)):
            temp.write(json.dumps(_obs_record(row,inst),sort_keys=True,separators=(",",":"))+"\n")
        temporary=Path(temp.name)
    temporary.replace(processed)
    manifest_dir=root/"manifests";manifest_dir.mkdir(parents=True,exist_ok=True)
    issues_path=manifest_dir/f"exclusions-{dataset}.jsonl"
    if clean_issues:
        existing=set(issues_path.read_text(encoding="utf-8").splitlines()) if issues_path.exists() else set()
        with issues_path.open("a",encoding="utf-8",newline="\n") as stream:
            for issue in clean_issues:
                encoded=json.dumps(issue.__dict__,sort_keys=True,separators=(",",":"))
                if encoded not in existing:stream.write(encoded+"\n")
    dataset_rows=[pair[0] for pair in final.values()]
    dates=[row.observed_at.date() for row in dataset_rows]
    manifest={"dataset":dataset,"original_filename":source.name,"source_url":source_url,
        "retrieved_at":retrieved_at.isoformat(),"file_size_bytes":source.stat().st_size,"sha256":digest,
        "license_access_notes":license_note,"coverage_start":min(dates).isoformat() if dates else None,
        "coverage_end":max(dates).isoformat() if dates else None,"record_count":len(accepted),
        "processed_total_records":len(dataset_rows),"excluded_count":len(clean_issues),
        "processing_status":"imported_with_exclusions" if clean_issues else "imported",
        "processed_file":processed.relative_to(root).as_posix(),"exclusions_file":issues_path.relative_to(root).as_posix() if clean_issues else None,
        "processed_sha256":hashlib.sha256(processed.read_bytes()).hexdigest(),
        "metadata":dict(metadata or {}),"instrument_count":len({row.instrument_id for row in dataset_rows})}
    manifest_path=manifest_dir/f"{dataset}-{digest[:16]}.json"
    if manifest_path.exists():
        # Preserve the original import counts while enriching older manifests with
        # the digest of the generated normalized file.
        previous=json.loads(manifest_path.read_text(encoding="utf-8"))
        previous.setdefault("processed_sha256",manifest["processed_sha256"])
        previous["excluded_count"]=manifest["excluded_count"]
        previous["exclusions_file"]=manifest["exclusions_file"]
        previous["processing_status"]=manifest["processing_status"]
        previous["metadata"]=manifest["metadata"]
        manifest_path.write_text(json.dumps(previous,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    else:manifest_path.write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    return HistoricalImportResult(dataset,raw_path.relative_to(root).as_posix(),processed.relative_to(root).as_posix(),
        manifest_path.relative_to(root).as_posix(),len(accepted),len(clean_issues),dict(instruments),tuple(clean_issues),digest)


def _datetime_for_session(session: date, hour: int, minute: int=0) -> datetime:
    return datetime.combine(session,time(hour,minute),tzinfo=IST)


def _reject_future_session(session: date, retrieved_at: datetime | None, label: str) -> None:
    retrieval=retrieved_at or datetime.now(UTC)
    _aware(retrieval,"retrieved_at")
    if session>retrieval.astimezone(IST).date():
        raise ValueError(f"{label} observation date is after file retrieval date")


def import_nse_udiff(path: str|Path,*,data_dir: str|Path="data",retrieved_at: datetime|None=None,
                     license_note: str="Authorized NSE CM-UDiFF file supplied by data owner; verify subscription and permitted uses.",
                     expected_sessions: Sequence[datetime]=()) -> HistoricalImportResult:
    source=Path(path);member,text=_read_csv_members(source);reader=csv.DictReader(text.splitlines())
    if not reader.fieldnames:raise ValueError("NSE UDiFF CSV has no header")
    headings={re.sub(r"[^a-z0-9]","",name.lower()) for name in reader.fieldnames}
    required={"traddt","isin","tckrsymb","sctysrs","opnpric","hghpric","lwpric","clspric","ttltradgvol"}
    missing=required-headings
    if missing:raise ValueError(f"file is not a supported NSE CM-UDiFF schema; missing headers: {', '.join(sorted(missing))}")
    rows=[];mapping={};issues=[];seen_by_instrument={}
    for number,row in enumerate(reader,2):
        h=_headers(row)
        try:
            segment=_field(row,h,"Sgmt",required=False,default="CM")
            kind=_field(row,h,"FinInstrmTp",required=False,default="STK")
            series=_field(row,h,"SctySrs")
            if segment!="CM" or kind!="STK" or series.upper()!="EQ":continue
            isin=_field(row,h,"ISIN");symbol=_field(row,h,"TckrSymb")
            if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]",isin):raise ValueError(f"invalid ISIN {isin!r}")
            session=_parse_date(_field(row,h,"TradDt"));_reject_future_session(session,retrieved_at,"NSE")
            observed=_datetime_for_session(session,15,30);available=_datetime_for_session(session,16,0)
            iid=f"NSE:{isin}"
            ohlc=[_decimal(_field(row,h,name),name) for name in ("OpnPric","HghPric","LwPric","ClsPric")]
            if any(value<=0 for value in ohlc):raise ValueError("OHLC prices must be positive")
            open_,high,low,close=ohlc
            if low>min(open_,close) or high<max(open_,close) or high<low:raise ValueError("invalid OHLC relationship")
            volume=_field(row,h,"TtlTradgVol")
            if not re.fullmatch(r"\d+",volume):raise ValueError("volume must be a non-negative integer")
            prices=[]
            for val in ohlc:
                paise=val*100
                if paise!=paise.to_integral_value():raise ValueError("equity quote has sub-paise precision")
                prices.append(int(paise))
            if int(volume)<0:raise ValueError("volume must be non-negative")
            inst=mapping.get(iid) or Instrument(iid,"EQUITY","INR",1,"liquid",isin,"unclassified",f"NSE CM UDiFF symbol={symbol} series={series}","paise_per_unit")
            mapping[iid]=inst;seen_by_instrument.setdefault(iid,[]).append(observed)
            provenance={"retrieved_at":(retrieved_at or datetime.fromtimestamp(source.stat().st_mtime,UTC)).isoformat(),
                "original_filename":source.name,"zip_member":member,"sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
                "source_instrument_id":f"{symbol}:{series}","symbol":symbol,"isin":isin,"series":series,
                "schema":"NSE CM-UDiFF ISO tags","price_fields":"rupees converted exactly to integer paise",
                "ohlc_paise":json.dumps(prices,separators=(",",":")),"volume_shares":str(int(volume)),
                "availability_basis":"assumed EOD report available at 16:00 Asia/Kolkata; caller must verify licensed source publication time"}
            rows.append(MarketObservation(iid,observed,available,prices[3],"INR","paise_per_unit","nse.cm.udiff",ObservationKind.HISTORICAL,provenance,frozenset({QualityFlag.VERIFIED})))
        except (ValueError,InvalidOperation,KeyError) as exc:
            issues.append(ImportIssue("INVALID_NSE_ROW",str(exc),source.name,number))
    rows,issues=_with_duplicate_issues(rows,issues,source.name)
    issues.extend(_missing_session_issues(mapping,seen_by_instrument,expected_sessions,source.name))
    return _commit_import("nse",source,data_dir,rows,mapping,issues,source_url=SOURCES["nse"],license_note=license_note,
        retrieved_at=retrieved_at,metadata={"schema":"NSE CM-UDiFF","zip_member":member,"equity_series":"EQ","trading_calendar":"explicit input only; no weekday inference"})


def import_nifty_csv(path: str|Path,*,return_type: str="price_return",data_dir: str|Path="data",
                     retrieved_at: datetime|None=None,license_note: str="Nifty Indices authorized export supplied by data owner; verify use and redistribution terms.") -> HistoricalImportResult:
    kind=return_type.strip().lower()
    if kind not in {"price_return","total_return"}:raise ValueError("return_type must be price_return or total_return")
    source=Path(path);reader=csv.DictReader(source.read_text(encoding="utf-8-sig").splitlines())
    if not reader.fieldnames:raise ValueError("Nifty CSV has no header")
    rows=[];issues=[];index_names=set();header=_headers({name:"" for name in reader.fieldnames})
    for number,row in enumerate(reader,2):
        h=_headers(row)
        try:
            date_raw=_field(row,h,"Date","Index Date","Historical Date")
            session=_parse_date(date_raw);_reject_future_session(session,retrieved_at,"Nifty")
            index_name=_field(row,h,"Index Name","IndexName",required=False,default="NIFTY 50")
            index_names.add(index_name)
            if "50" not in index_name.upper():raise ValueError(f"unsupported index for this adapter: {index_name}")
            if kind=="price_return":
                close=_field(row,h,"Close","Closing Index Value","Index Value")
            else:
                close=_field(row,h,"Total Returns Index","Net Total Return Index","TRI","Total Return Index Value")
            level=_decimal(close,"index level")
            if level<=0:raise ValueError("index level must be positive")
            iid="NIFTY:50:TRI" if kind=="total_return" else "NIFTY:50:PR"
            observed=_datetime_for_session(session,15,30);available=_datetime_for_session(session,16,0)
            instrument=Instrument(iid,"INDEX","INDEX",1,"liquid","NSE_INDICES","benchmark",f"Nifty Indices {kind} export", "index_points")
            provenance={"retrieved_at":(retrieved_at or datetime.fromtimestamp(source.stat().st_mtime,UTC)).isoformat(),
                "original_filename":source.name,"sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
                "source_instrument_id":index_name,"index_name":index_name,"return_type":kind,
                "availability_basis":"assumed public EOD report available at 16:00 Asia/Kolkata; verify report-specific publication time"}
            rows.append(MarketObservation(iid,observed,available,level,"INDEX","index_points","niftyindices.historical",ObservationKind.HISTORICAL,provenance,frozenset({QualityFlag.VERIFIED})))
        except (ValueError,InvalidOperation,KeyError) as exc:
            issues.append(ImportIssue("INVALID_NIFTY_ROW",str(exc),source.name,number))
    rows,issues=_with_duplicate_issues(rows,issues,source.name)
    return _commit_import("nifty",source,data_dir,rows,{row.instrument_id:Instrument(row.instrument_id,"INDEX","INDEX",1,"liquid","NSE_INDICES","benchmark",f"Nifty Indices {kind} export","index_points") for row in rows},issues,
        source_url=SOURCES["nifty"],license_note=license_note,retrieved_at=retrieved_at,
        metadata={"index_names":", ".join(sorted(index_names)),"return_type":kind,"schema":"Nifty index historical CSV"})


def import_amfi_nav(path: str|Path,*,data_dir: str|Path="data",retrieved_at: datetime|None=None,
                    license_note: str="AMFI official public NAV download; local use recorded, redistribution rights not assumed.") -> HistoricalImportResult:
    source=Path(path);raw=source.read_text(encoding="utf-8-sig");rows=[];mapping={};issues=[];schema_seen=False
    digest=hashlib.sha256(source.read_bytes()).hexdigest();retrieval=retrieved_at or datetime.fromtimestamp(source.stat().st_mtime,UTC)
    current_category="unspecified"
    for number,line in enumerate(raw.splitlines(),1):
        text=line.strip()
        if not text:continue
        if text.lower().startswith("scheme code;"):
            schema_seen=True;continue
        if text.lower().startswith("open ended schemes(") or text.lower().startswith("close ended schemes(") or text.lower().startswith("interval fund schemes("):
            current_category=text
        fields=text.split(";")
        if len(fields)!=8 or not fields[0].strip().isdigit():continue
        try:
            code=fields[0].strip();isin_growth=fields[1].strip();isin_reinvest=fields[2].strip()
            name=fields[3].strip();plan=fields[4].strip();option=fields[5].strip()
            if not name:raise ValueError("scheme name is missing")
            value=_decimal(fields[6],"NAV")
            if value<=0:raise ValueError("NAV must be positive")
            session=_parse_date(fields[7]);_reject_future_session(session,retrieval,"AMFI");iid=f"AMFI:{code}"
            observed=_datetime_for_session(session,15,30);available=_datetime_for_session(session,23,59)
            instrument=mapping.get(iid) or Instrument(iid,"MUTUAL_FUND","INR",1,"illiquid",name,"mutual_fund",
                f"AMFI scheme_code={code} isin_growth={isin_growth} isin_reinvestment={isin_reinvest}","INR_per_unit")
            mapping[iid]=instrument
            provenance={"retrieved_at":retrieval.isoformat(),"original_filename":source.name,"sha256":digest,
                "source_instrument_id":code,"scheme_code":code,"isin_growth":isin_growth,"isin_reinvestment":isin_reinvest,
                "scheme_name":name,"plan":plan,"option":option,"scheme_category":current_category,
                "schema":"AMFI semicolon text: Scheme Code; ISIN Div Payout/ISIN Growth; ISIN Div Reinvestment; Scheme Name; Plan; Option; Net Asset Value; Date",
                "availability_basis":"conservative inferred 23:59 Asia/Kolkata on NAV date; AMFI file has no row-level publication timestamp"}
            rows.append(MarketObservation(iid,observed,available,value,"INR","INR_per_unit","amfi.nav.history",ObservationKind.HISTORICAL,provenance,frozenset({QualityFlag.VERIFIED})))
        except (ValueError,InvalidOperation) as exc:
            issues.append(ImportIssue("INVALID_AMFI_ROW",str(exc),source.name,number,f"AMFI:{fields[0].strip()}"))
    if not schema_seen:raise ValueError("file does not contain the observed AMFI NAV text schema header")
    rows,issues=_with_duplicate_issues(rows,issues,source.name)
    return _commit_import("amfi",source,data_dir,rows,mapping,issues,source_url=SOURCES["amfi"],license_note=license_note,
        retrieved_at=retrieved_at,metadata={"schema":"8-field semicolon NAV text","nav_unit":"INR per scheme unit","availability":"inferred 23:59 IST on NAV date"})


def import_rbi_csv(path: str|Path,*,series_id: str,unit: str,frequency: str,currency: str="DATA",
                   data_dir: str|Path="data",retrieved_at: datetime|None=None,
                   license_note: str="Official DBIE export supplied by data owner; series-specific reuse terms must be verified.") -> HistoricalImportResult:
    if not series_id.strip() or not unit.strip() or not frequency.strip():raise ValueError("RBI series_id, unit and frequency are required")
    if currency not in {"DATA","INR"}:raise ValueError("RBI currency must be DATA or INR")
    source=Path(path);reader=csv.DictReader(source.read_text(encoding="utf-8-sig").splitlines())
    if not reader.fieldnames:raise ValueError("RBI CSV has no header")
    rows=[];issues=[];iid=f"RBI:{series_id}";instrument=Instrument(iid,"MACRO_SERIES",currency,1,"unknown","RESERVE_BANK_OF_INDIA",series_id,
        f"RBI DBIE series={series_id} frequency={frequency}",unit)
    for number,row in enumerate(reader,2):
        h=_headers(row)
        try:
            observed_raw=_field(row,h,"observation_date","date","period","time period")
            observed_date=_parse_date(observed_raw);_reject_future_session(observed_date,retrieved_at,"RBI")
            observed=_datetime_for_session(observed_date,0)
            value=_decimal(_field(row,h,"value","observation","data value"),"RBI observation")
            available_raw=_field(row,h,"published_at","availability_timestamp","release_timestamp",required=False)
            available=_timestamp(available_raw) if available_raw else None
            row_unit=_field(row,h,"unit","units",required=False,default=unit)
            if row_unit!=unit:raise ValueError(f"row unit {row_unit!r} does not match declared series unit {unit!r}")
            provenance={"retrieved_at":(retrieved_at or datetime.fromtimestamp(source.stat().st_mtime,UTC)).isoformat(),
                "original_filename":source.name,"sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
                "source_instrument_id":series_id,"series_id":series_id,"frequency":frequency,"source_unit":unit,
                "availability_basis":"source release timestamp" if available else "unknown; excluded from point-in-time queries"}
            rows.append(MarketObservation(iid,observed,available,value,currency,unit,"rbi.dbie",ObservationKind.HISTORICAL,provenance,frozenset({QualityFlag.VERIFIED})))
        except (ValueError,InvalidOperation,KeyError) as exc:
            issues.append(ImportIssue("INVALID_RBI_ROW",str(exc),source.name,number,iid))
    rows,issues=_with_duplicate_issues(rows,issues,source.name)
    return _commit_import("rbi",source,data_dir,rows,{iid:instrument},issues,source_url=SOURCES["rbi"],license_note=license_note,
        retrieved_at=retrieved_at,metadata={"series_id":series_id,"frequency":frequency,"unit":unit,"currency":currency,"schema":"DBIE-exported CSV mapped to date/value plus optional published_at"})


def import_trading_calendar(path: str|Path) -> tuple[datetime,...]:
    """Read owner-supplied official exchange session CSV; never infer weekdays."""
    source=Path(path);reader=csv.DictReader(source.read_text(encoding="utf-8-sig").splitlines())
    if not reader.fieldnames:raise ValueError("calendar file has no header")
    result=[]
    for row in reader:
        h=_headers(row);value=_field(row,h,"date","session_date","trading_date")
        result.append(_datetime_for_session(_parse_date(value),15,30))
    if not result:raise ValueError("calendar contains no sessions")
    if tuple(sorted(set(result)))!=tuple(result):raise ValueError("calendar sessions must be unique and chronological")
    return tuple(result)


def _with_duplicate_issues(rows,issues,filename):
    groups={}
    for row in rows:groups.setdefault((row.instrument_id,row.observed_at,row.unit),[]).append(row)
    duplicated={key for key,items in groups.items() if len(items)>1}
    if duplicated:
        issues=list(issues)+[ImportIssue("DUPLICATE_OBSERVATION","all duplicate instrument/session records excluded",filename,None,iid,when.isoformat()) for iid,when,_ in duplicated]
    return [row for row in rows if (row.instrument_id,row.observed_at,row.unit) not in duplicated],issues


def _missing_session_issues(instruments,seen,calendar,filename):
    issues=[]
    if not calendar:return issues
    for iid in instruments:
        observed=set(seen.get(iid,()))
        if not observed:continue
        start=min(observed);end=max(observed)
        for session in calendar:
            if start<=session<=end and session not in observed:
                issues.append(ImportIssue("MISSING_TRADING_SESSION","no observation for an official supplied exchange session",filename,None,iid,session.isoformat()))
    return issues


class HistoricalFileProvider(MarketDataProvider):
    """Read normalized historical JSONL records through the Phase 2 provider contract."""
    def __init__(self,data_dir: str|Path="data"):
        self.data_dir=Path(data_dir);self._observations=[];self._instruments={};seen={}
        processed=self.data_dir/"processed"
        for path in sorted(processed.rglob("*.jsonl")) if processed.exists() else ():
            for line_number,line in enumerate(path.read_text(encoding="utf-8").splitlines(),1):
                try:record=json.loads(line);row=_record_observation(record);instrument=_record_instrument(record)
                except Exception as exc:raise ValueError(f"invalid processed historical record {path}:{line_number}: {exc}") from exc
                if row.kind is not ObservationKind.HISTORICAL:raise ValueError("historical data store refuses non-historical observations")
                if instrument.instrument_id!=row.instrument_id:raise ValueError("processed instrument mapping does not match observation ID")
                identity=(row.instrument_id,row.observed_at,row.unit)
                old=seen.get(identity)
                if old and (old.value,old.currency)!=(row.value,row.currency):raise ValueError(f"conflicting processed duplicate: {identity}")
                if old:continue
                seen[identity]=row;self._observations.append(row)
                self._instruments[row.instrument_id]=instrument
        self._observations.sort(key=lambda row:(row.observed_at,row.instrument_id))

    @property
    def instruments(self)->Mapping[str,Instrument]:return dict(self._instruments)

    def observations(self,instrument_ids: Sequence[str],*,as_of: datetime)->tuple[MarketObservation,...]:
        _aware(as_of,"as_of");requested=set(instrument_ids);unknown=requested-self._instruments.keys()
        if unknown:raise KeyError(f"unknown historical instrument IDs: {', '.join(sorted(unknown))}")
        return tuple(row for row in self._observations if row.instrument_id in requested and row.observed_at<=as_of and row.available_at is not None and row.available_at<=as_of)

    def report(self)->dict:
        by_id={iid:[] for iid in self._instruments}
        for row in self._observations:by_id[row.instrument_id].append(row.observed_at.date())
        nse_ids=[iid for iid in by_id if iid.startswith(("NSE:","NSEEQ:"))]
        nifty_ids=[iid for iid in by_id if iid.startswith("NIFTY:50:")]
        overlap={};eligible_pairs=[]
        for benchmark in nifty_ids:
            benchmark_sessions=set(by_id[benchmark]);overlap[benchmark]={}
            for iid in nse_ids:
                count=len(benchmark_sessions.intersection(by_id[iid]))
                overlap[benchmark][iid]=count
                if count>=504:eligible_pairs.append({"benchmark_id":benchmark,"instrument_id":iid,"overlap_sessions":count})
        datasets=[]
        manifest_dir=self.data_dir/"manifests"
        for path in sorted(manifest_dir.glob("*.json")) if manifest_dir.exists() else ():
            datasets.append(json.loads(path.read_text(encoding="utf-8")))
        instruments=[]
        for iid,dates in sorted(by_id.items()):
            inst=self._instruments[iid]
            instruments.append({"instrument_id":iid,"source_instrument_id":inst.provenance,
                "category":inst.asset_class,"currency":inst.currency,"unit":inst.market_unit or "paise_per_unit",
                "sessions":len(set(dates)),"coverage_start":min(dates).isoformat() if dates else None,
                "coverage_end":max(dates).isoformat() if dates else None,"eligible_504_sessions":len(set(dates))>=504})
        return {"historical_records":len(self._observations),"instrument_count":len(self._instruments),
            "datasets":datasets,"instruments":instruments,"nse_universe_instruments":len(nse_ids),
            "nifty_equity_overlap_sessions":overlap,"eligible_504_equity_benchmark_pairs":eligible_pairs,
            "calendar_note":"Missing sessions can only be assessed against a supplied actual exchange calendar; no weekday inference is performed."}

