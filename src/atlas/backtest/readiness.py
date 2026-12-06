"""Central fail-closed readiness assessment for supplied historical datasets."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from atlas.backtest.accounting import ActionCoverage
from atlas.backtest.accounting import corporate_action_id
from atlas.backtest.contracts import BacktestConfig
from atlas.market_data.nse_equity import SYMBOLS
from atlas.market_data.corporate_actions import CorporateAction


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    status: str
    reason: str
    evidence: Mapping[str, object]

    def __post_init__(self) -> None:
        if not self.name.strip() or self.status not in {"PASS", "BLOCKED", "RESTRICTED"} or not self.reason.strip():
            raise ValueError("readiness checks require a name, supported status and reason")
        object.__setattr__(self, "evidence", MappingProxyType(dict(self.evidence)))


@dataclass(frozen=True)
class HistoricalReadinessResult:
    status: str
    checks: tuple[ReadinessCheck, ...]
    universe: tuple[str, ...]
    start_session: date
    end_session: date
    total_return_required: bool = True

    def __post_init__(self) -> None:
        if self.status not in {"READY", "READY_WITH_RESTRICTIONS", "BLOCKED"}:
            raise ValueError("unsupported readiness outcome")
        if not isinstance(self.total_return_required, bool):
            raise TypeError("total_return_required must be bool")
        object.__setattr__(self, "checks", tuple(self.checks))
        object.__setattr__(self, "universe", tuple(self.universe))
        if any(row.status == "BLOCKED" for row in self.checks) and self.status != "BLOCKED":
            raise ValueError("blocked readiness checks require an overall BLOCKED status")
        has_restrictions = any(row.status == "RESTRICTED" for row in self.checks)
        if self.status == "READY" and has_restrictions:
            raise ValueError("restricted checks require READY_WITH_RESTRICTIONS or BLOCKED")
        if self.status == "READY_WITH_RESTRICTIONS" and not has_restrictions:
            raise ValueError("READY_WITH_RESTRICTIONS requires at least one restricted check")

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(f"{check.name}: {check.reason}" for check in self.checks
                     if check.status != "PASS")


def evaluate_historical_readiness(*, data_root: str | Path, config: BacktestConfig,
        held_instruments: Sequence[str] | None = None, data_rights_evidence: str | Path | None = None,
        data_rights_review_confirmed: bool = False,
        total_return_required: bool = True, statutory_costs_reviewed: bool = False,
        liquidity_assumptions_reviewed: bool = False,
        corporate_action_coverage: ActionCoverage | None = None) -> HistoricalReadinessResult:
    """Inspect only the supplied ATLAS data tree and explicit run inputs.

    A missing owner agreement is never inferred from source URLs or manifest
    wording. `data_rights_evidence` must be provided explicitly; its presence
    is recorded as evidence supplied, not as an independent legal opinion.
    """
    if not isinstance(config, BacktestConfig):
        raise TypeError("config must be BacktestConfig")
    root = Path(data_root).resolve()
    checks: list[ReadinessCheck] = []
    raw_hashes: dict[str, str] = {}
    manifest_paths = sorted((root / "manifests").glob("*.json")) if (root / "manifests").is_dir() else []
    manifests: list[tuple[Path, dict]] = []
    malformed: list[str] = []
    for path in manifest_paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("dataset") in {"nse", "nifty"}:
                manifests.append((path, record))
        except (OSError, json.JSONDecodeError):
            malformed.append(path.name)
    verified_raw = 0
    verified_processed = 0
    raw_missing: list[str] = []
    processed_missing: list[str] = []
    provenance_missing: list[str] = []
    for path, row in manifests:
        original = row.get("original_filename")
        raw_candidates = [root / directory / original for directory in
                          ("raw/nse_equity", "raw/nse", "raw/nifty") if original]
        raw_path = next((candidate for candidate in raw_candidates if candidate.is_file()), None)
        if raw_path is None:
            raw_missing.append(str(original or path.name))
        else:
            actual = sha256(raw_path.read_bytes()).hexdigest()
            if actual != str(row.get("sha256", "")).lower():
                raw_missing.append(f"{original}: raw SHA-256 mismatch")
            else:
                verified_raw += 1
                raw_hashes[f"raw:{original}"] = actual
        processed_rel = row.get("processed_file")
        processed_path = root / processed_rel if processed_rel else None
        if not processed_path or not processed_path.is_file():
            processed_missing.append(str(processed_rel or path.name))
        else:
            actual = sha256(processed_path.read_bytes()).hexdigest()
            if actual != str(row.get("processed_sha256", "")).lower():
                processed_missing.append(f"{processed_rel}: processed SHA-256 mismatch")
            else:
                verified_processed += 1
                raw_hashes[f"processed:{processed_rel}"] = actual
        if not row.get("source_url") or not row.get("retrieved_at") or not row.get("original_filename"):
            provenance_missing.append(path.name)
    checks.append(ReadinessCheck("dataset_hashes_and_provenance",
        "PASS" if (manifests and not malformed and not raw_missing and not processed_missing and not provenance_missing)
        else "BLOCKED",
        "all discovered NSE/Nifty raw and processed files match their manifests"
        if manifests and not malformed and not raw_missing and not processed_missing and not provenance_missing
        else "manifest, raw/processed file, SHA-256 or provenance verification failed",
        {"manifest_count": len(manifests), "verified_raw_files": verified_raw,
         "verified_processed_files": verified_processed, "raw_errors": tuple(raw_missing),
         "processed_errors": tuple(processed_missing), "provenance_errors": tuple(provenance_missing),
         "malformed_manifests": tuple(malformed)}))

    by_symbol: dict[str, dict] = {}
    nifty_manifests = []
    for path, row in manifests:
        if row.get("dataset") == "nse":
            metadata = row.get("metadata", {})
            symbol = str(metadata.get("series_id", "")).replace("securitywise-", "").upper()
            if symbol:
                by_symbol[symbol] = row
        elif row.get("dataset") == "nifty":
            nifty_manifests.append(row)

    cutoff = datetime.combine(config.end_session, config.decision_time.replace(tzinfo=None),
                              ZoneInfo(config.exchange_timezone))
    benchmark_records: list[dict] = []
    benchmark_path = root / "processed/benchmarks/history.jsonl"
    if benchmark_path.is_file():
        try:
            benchmark_records = [json.loads(line) for line in benchmark_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, json.JSONDecodeError):
            benchmark_records = []
    tri_dates: set[date] = set()
    tri_calendar_all: set[date] = set()
    pr_dates: set[date] = set()
    benchmark_errors: list[str] = []
    for record in benchmark_records:
        observation = record.get("observation", {})
        if observation.get("kind") != "historical" or observation.get("available_at") is None:
            continue
        try:
            observed = datetime.fromisoformat(observation["observed_at"])
            available = datetime.fromisoformat(observation["available_at"])
            if observed.tzinfo is not None:
                source_session = observed.astimezone(ZoneInfo("Asia/Kolkata")).date()
                if observation.get("instrument_id") == "NIFTY:50:TRI": tri_calendar_all.add(source_session)
            if (observed.tzinfo is None or available.tzinfo is None or available > cutoff
                    or observed.date() < config.start_session or observed.date() > config.end_session):
                continue
            if (observation.get("currency") != "INDEX" or observation.get("unit") != "index_points"
                    or observation.get("kind") != "historical" or Decimal(str(observation.get("value", "0"))) <= 0
                    or not record.get("instrument", {}).get("provenance")):
                benchmark_errors.append(f"invalid benchmark value/unit/provenance at {observation.get('observed_at')}")
                continue
            session = observed.astimezone(ZoneInfo("Asia/Kolkata")).date()
            if observation.get("instrument_id") == "NIFTY:50:TRI": tri_dates.add(session)
            if observation.get("instrument_id") == "NIFTY:50:PR": pr_dates.add(session)
        except (KeyError, ValueError, TypeError, InvalidOperation):
            continue
    requested_symbols = tuple(sorted(iid.split(":", 1)[1] for iid in config.universe
                                     if iid.startswith("NSEEQ:") and iid.split(":", 1)[1] in SYMBOLS))
    eligible_sets: list[set[date]] = []
    calendar_errors: list[str] = list(benchmark_errors)
    symbols_missing = sorted(set(requested_symbols) - by_symbol.keys())
    for symbol in requested_symbols:
        row = by_symbol.get(symbol)
        if not row:
            continue
        file_path = root / row.get("processed_file", "")
        eligible_dates: set[date] = set()
        all_dates: set[date] = set()
        try:
            for line in file_path.read_text(encoding="utf-8").splitlines():
                if not line.strip(): continue
                observation = json.loads(line).get("observation", {})
                if observation.get("instrument_id") != f"NSEEQ:{symbol}": continue
                observed = datetime.fromisoformat(observation["observed_at"])
                available = datetime.fromisoformat(observation["available_at"]) if observation.get("available_at") else None
                if observed.tzinfo is None: continue
                session = observed.astimezone(ZoneInfo("Asia/Kolkata")).date()
                all_dates.add(session)
                if (observation.get("kind") != "historical" or observation.get("currency") != "INR"
                        or observation.get("unit") != "paise_per_unit" or int(observation.get("value", 0)) <= 0
                        or not observation.get("source") or not observation.get("provenance", {}).get("sha256")):
                    calendar_errors.append(f"{symbol}: invalid price units, value or source provenance at {session}")
                    continue
                if (available is not None and available.tzinfo is not None and available <= cutoff
                        and config.start_session <= session <= config.end_session):
                    eligible_dates.add(session)
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            calendar_errors.append(f"{symbol}: processed rows could not be validated")
        eligible_sets.append(eligible_dates & tri_dates)
        if all_dates != tri_calendar_all:
            calendar_errors.append(f"{symbol}: source EQ calendar does not exactly match supplied Nifty TRI calendar")
    common = set.intersection(*eligible_sets, tri_dates) if eligible_sets and tri_dates else set()
    calendar_check_status = "PASS" if len(common) >= 504 and not symbols_missing and not calendar_errors else "BLOCKED"
    checks.append(ReadinessCheck("point_in_time_common_sessions_and_tri",
        calendar_check_status,
        "at least 504 common point-in-time-eligible sessions align with Nifty 50 TRI"
        if calendar_check_status == "PASS" else "fewer than 504 common eligible sessions, missing universe files, or calendar mismatch",
        {"eligible_common_sessions": len(common), "session_start": min(common).isoformat() if common else None,
         "session_end": max(common).isoformat() if common else None,
         "tri_eligible_sessions": len(tri_dates), "pr_eligible_sessions": len(pr_dates),
         "requested_symbols": requested_symbols, "missing_symbols": tuple(symbols_missing),
         "calendar_errors": tuple(dict.fromkeys(calendar_errors)), "as_of": cutoff.isoformat(),
         "tri_id": "NIFTY:50:TRI", "pr_id_separate": "NIFTY:50:PR"}))

    supplied_hashes = set(config.data_hashes.values())
    missing_pins = sorted(set(raw_hashes.values()) - supplied_hashes)
    action_path = root / "corporate_actions/nse_verified_actions.json"
    action_hash = sha256(action_path.read_bytes()).hexdigest() if action_path.is_file() else None
    if action_hash:
        raw_hashes["corporate_actions:nse_verified_actions.json"] = action_hash
        if action_hash not in supplied_hashes:
            missing_pins.append("corporate_actions:nse_verified_actions.json")
    checks.append(ReadinessCheck("run_configuration_hash_pins",
        "PASS" if config.data_hashes and not missing_pins else "BLOCKED",
        "run config pins all verified dataset and action hashes" if config.data_hashes and not missing_pins
        else "run config lacks one or more verified raw, processed or corporate-action hashes",
        {"configured_hash_keys": tuple(sorted(config.data_hashes)), "missing_hash_pins": tuple(missing_pins),
         "corporate_action_sha256": action_hash}))

    has_assumption = bool(config.availability_assumption_version.strip())
    checks.append(ReadinessCheck("availability_and_execution_assumptions",
        "PASS" if has_assumption else "BLOCKED",
        "versioned availability and cost assumptions are pinned"
        if has_assumption else "availability or execution assumption version is missing",
        {"availability_assumption_version": config.availability_assumption_version,
         "cost_model_version": config.cost_model_version,
         "availability_is_source_confirmed": False if "nse-eod-next-session-0915-ist-v1" in config.availability_assumption_version else None,
         "execution_model": "daily-bar session open proxy"}))

    action_rows: list[dict] = []
    action_errors: list[str] = []
    coverage_from_file = {}
    if action_path.is_file():
        try:
            action_doc = json.loads(action_path.read_text(encoding="utf-8"))
            action_rows = action_doc.get("actions", [])
            coverage_from_file = action_doc.get("coverage", {})
            for row in action_rows:
                try:
                    action = CorporateAction(
                        row["instrument_id"], row["action_type"], date.fromisoformat(row["effective_date"]),
                        datetime.fromisoformat(row["available_at"]), row.get("ratio_new"), row.get("ratio_old"),
                        row.get("cash_per_share_paise"), row["source_url"], row["source_note"],
                        row.get("child_instrument_id"),
                        date.fromisoformat(row["record_date"]) if row.get("record_date") else None,
                        date.fromisoformat(row["payment_date"]) if row.get("payment_date") else None)
                    if not action.source_url.startswith("https://") or corporate_action_id(action) == "":
                        action_errors.append("corporate action source URL or event identity is invalid")
                except (KeyError, TypeError, ValueError) as exc:
                    action_errors.append(f"corporate-action row is invalid: {exc}")
        except (OSError, json.JSONDecodeError):
            pass
    sourced_coverage = ActionCoverage(
        dividends_complete=bool(coverage_from_file.get("dividend_events_complete", False)),
        splits_complete=bool(coverage_from_file.get("share_split_events_complete", False)),
        bonuses_complete=bool(coverage_from_file.get("share_action_universe_complete", False)),
        demergers_complete=bool(coverage_from_file.get("demerger_events_complete", False)))
    if corporate_action_coverage is not None and not isinstance(corporate_action_coverage, ActionCoverage):
        raise TypeError("corporate_action_coverage must be ActionCoverage")
    if corporate_action_coverage is None:
        coverage = sourced_coverage
    else:
        requested = corporate_action_coverage
        for name in ("dividends_complete", "splits_complete", "bonuses_complete", "demergers_complete"):
            if getattr(requested, name) and not getattr(sourced_coverage, name):
                action_errors.append(f"caller coverage assertion for {name} exceeds supplied sourced coverage")
        coverage = ActionCoverage(**{name: getattr(requested, name) and getattr(sourced_coverage, name)
            for name in ("dividends_complete", "splits_complete", "bonuses_complete", "demergers_complete")})
    held = set(held_instruments if held_instruments is not None else config.universe)
    start, end = config.start_session, config.end_session
    itc_action = next((row for row in action_rows if row.get("instrument_id") == "NSEEQ:ITC"
                       and row.get("action_type") == "DEMERGER"
                       and start.isoformat() <= str(row.get("effective_date", "")) <= end.isoformat()), None)
    child_available = False
    child_row = by_symbol.get("ITCHOTELS")
    if child_row and "NSEEQ:ITCHOTELS" in config.universe:
        child_dates: set[date] = set()
        try:
            child_file = root / child_row["processed_file"]
            for line in child_file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obs = json.loads(line).get("observation", {})
                available = datetime.fromisoformat(obs["available_at"]) if obs.get("available_at") else None
                observed = datetime.fromisoformat(obs["observed_at"])
                if available and available.tzinfo and observed.tzinfo and available <= cutoff:
                    child_dates.add(observed.astimezone(ZoneInfo("Asia/Kolkata")).date())
            required_child_dates = ({d for d in config.calendar_sessions
                if max(start, date.fromisoformat(itc_action["effective_date"])) <= d <= end}
                if itc_action else set())
            child_available = bool(required_child_dates) and required_child_dates.issubset(child_dates)
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            child_available = False
    action_gaps = []
    if not coverage.dividends_complete: action_gaps.append("complete dividend history is unavailable")
    if not coverage.splits_complete: action_gaps.append("complete split history is unavailable")
    if not coverage.bonuses_complete: action_gaps.append("complete bonus/share-action coverage is unavailable")
    if not coverage.demergers_complete: action_gaps.append("complete demerger history is unavailable")
    action_gaps.extend(action_errors)
    if itc_action and "NSEEQ:ITC" in held and not child_available:
        action_gaps.append("ITC is held across its sourced demerger but ITC Hotels is not in the configured universe with historical prices")
    action_status = "PASS" if not action_gaps else ("BLOCKED" if total_return_required or (itc_action and "NSEEQ:ITC" in held) else "RESTRICTED")
    checks.append(ReadinessCheck("corporate_action_eligibility", action_status,
        "sourced corporate actions cover held securities for the requested return claim" if not action_gaps
        else "; ".join(action_gaps),
        {"action_ledger_path": str(action_path), "action_ledger_sha256": action_hash,
         "sourced_action_count": len(action_rows), "coverage": coverage,
         "held_instruments": tuple(sorted(held)), "itc_demerger_in_window": bool(itc_action),
         "child_instrument_prices_available": child_available,
         "total_return_required": total_return_required}))

    evidence_path = Path(data_rights_evidence).resolve() if data_rights_evidence else None
    if not isinstance(data_rights_review_confirmed, bool):
        raise TypeError("data_rights_review_confirmed must be bool")
    rights_errors: list[str] = []
    rights_record: dict = {}
    if not evidence_path or not evidence_path.is_file():
        rights_errors.append("source agreement/review evidence file is missing")
    else:
        try:
            rights_record = json.loads(evidence_path.read_text(encoding="utf-8"))
            if not isinstance(rights_record, dict):
                rights_errors.append("rights review file must contain a JSON object")
            else:
                if rights_record.get("review_status") != "VERIFIED":
                    rights_errors.append("rights review record is not marked VERIFIED")
                if not str(rights_record.get("reviewed_by", "")).strip() or not rights_record.get("reviewed_at"):
                    rights_errors.append("rights review record lacks reviewer or timestamp")
                reviewed_at = datetime.fromisoformat(rights_record["reviewed_at"])
                if reviewed_at.tzinfo is None:
                    rights_errors.append("rights review timestamp must be timezone-aware")
                permitted_sources = set(rights_record.get("permitted_sources", ()))
                if not {"NSE", "Nifty Indices"}.issubset(permitted_sources):
                    rights_errors.append("reviewed source list must explicitly cover NSE and Nifty Indices")
                if "historical_backtesting" not in set(rights_record.get("permitted_uses", ())):
                    rights_errors.append("reviewed use scope does not explicitly permit historical backtesting")
                try:
                    coverage_start = date.fromisoformat(rights_record["coverage_start"])
                    coverage_end = date.fromisoformat(rights_record["coverage_end"])
                    if coverage_start > config.start_session or coverage_end < config.end_session:
                        rights_errors.append("reviewed permission date range does not cover the configured run")
                except (KeyError, TypeError, ValueError):
                    rights_errors.append("rights review record lacks a valid covered date range")
                document_rel = rights_record.get("agreement_file")
                agreement_path = (evidence_path.parent / document_rel).resolve() if isinstance(document_rel, str) else None
                expected_doc_hash = str(rights_record.get("agreement_sha256", "")).lower()
                if (agreement_path is None or not agreement_path.is_file() or len(expected_doc_hash) != 64
                        or sha256(agreement_path.read_bytes()).hexdigest() != expected_doc_hash):
                    rights_errors.append("referenced source agreement is missing or fails its recorded SHA-256")
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            rights_errors.append(f"rights evidence could not be validated: {exc}")
    if not data_rights_review_confirmed:
        rights_errors.append("explicit caller confirmation of the documented rights review is missing")
    rights_ok = not rights_errors
    checks.append(ReadinessCheck("nse_nifty_intended_use_rights", "PASS" if rights_ok else "BLOCKED",
        "hashed source agreements and a scoped review record were supplied and explicitly confirmed by the caller" if rights_ok else
        "; ".join(rights_errors),
        {"evidence_file": str(evidence_path) if evidence_path else None,
         "caller_review_confirmed": data_rights_review_confirmed,
         "review_status": rights_record.get("review_status"),
         "permitted_sources": rights_record.get("permitted_sources"),
         "permitted_uses": rights_record.get("permitted_uses"),
         "agreement_sha256": rights_record.get("agreement_sha256"),
         "manifest_license_notes": tuple(str(row.get("license_access_notes", "")) for _, row in manifests
             if row.get("dataset") in {"nse", "nifty"})}))

    cost_status = "PASS" if statutory_costs_reviewed else "RESTRICTED"
    checks.append(ReadinessCheck("statutory_cost_assumptions", cost_status,
        "cost assumptions were explicitly reviewed" if statutory_costs_reviewed else
        "configured costs are educational assumptions; Indian statutory charges have not been verified",
        {"cost_model_version": config.cost_model_version, "reviewed": statutory_costs_reviewed}))
    liquidity_status = "PASS" if liquidity_assumptions_reviewed else "RESTRICTED"
    checks.append(ReadinessCheck("liquidity_and_execution_assumptions", liquidity_status,
        "liquidity and open-fill assumptions were explicitly reviewed" if liquidity_assumptions_reviewed else
        "daily-bar open and prior-volume participation remain simplified execution assumptions",
        {"reviewed": liquidity_assumptions_reviewed, "execution_model": "daily-bar open proxy"}))

    selected_full = set(config.universe) == {f"NSEEQ:{symbol}" for symbol in SYMBOLS}
    checks.append(ReadinessCheck("universe_scope", "RESTRICTED",
        "results are limited to the fixed selected 11-stock universe and do not generalize to the market",
        {"universe": config.universe, "full_selected_11_stock_set": selected_full,
         "historical_constituent_reconstruction": False}))

    if any(check.status == "BLOCKED" for check in checks): outcome = "BLOCKED"
    elif any(check.status == "RESTRICTED" for check in checks): outcome = "READY_WITH_RESTRICTIONS"
    else: outcome = "READY"
    return HistoricalReadinessResult(outcome, tuple(checks), tuple(config.universe), start, end,
                                     total_return_required)

