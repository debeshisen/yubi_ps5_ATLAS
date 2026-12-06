"""Independent, read-only audit of persisted multi-session backtest artifacts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import ceil, isclose, sqrt
from pathlib import Path
from statistics import mean, stdev
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from atlas.backtest.artifacts import RunArtifactStore
from atlas.backtest.accounting import ZERO_HASH


@dataclass(frozen=True)
class AuditFinding:
    code: str
    severity: str
    message: str
    event_id: str | None = None


@dataclass(frozen=True)
class BacktestAuditReport:
    status: str
    run_id: str | None
    findings: tuple[AuditFinding, ...]
    ledger_event_count: int
    artifact_sha256: str | None


class BacktestAuditor:
    """Recompute artifact integrity and account state without using runner summaries.

    The auditor parses the persisted JSON event stream, independently hashes
    each event, reduces cash/positions/receivables, checks fills and valuations,
    then recomputes reported statistical values from the reconstructed path.
    It is read-only and never repairs or rewrites an artifact.
    """

    _CORE_METRICS = {
        "daily_return_observations", "cumulative_return", "time_weighted_return", "xirr", "cagr",
        "annualized_volatility", "sharpe_ratio", "sortino_ratio", "maximum_drawdown",
        "maximum_drawdown_duration_sessions", "historical_var", "historical_cvar",
        "total_transaction_costs_paise", "turnover_paise", "benchmark_tri_return",
        "beta_tri", "tracking_error_tri", "information_ratio_tri", "benchmark_pr_return",
        "beta_pr", "tracking_error_pr", "information_ratio_pr",
    }

    def audit(self, artifact_path: str | Path, *, dataset_files: Mapping[str, str | Path] | None = None) -> BacktestAuditReport:
        path = Path(artifact_path)
        findings: list[AuditFinding] = []
        try:
            artifact, artifact_digest = RunArtifactStore.read_verified(path)
        except FileNotFoundError as exc:
            return BacktestAuditReport("INCONCLUSIVE", None,
                (AuditFinding("ARTIFACT_MISSING", "INCONCLUSIVE", f"required run artifact or digest is missing: {exc}"),), 0, None)
        except (ValueError, json.JSONDecodeError, OSError) as exc:
            return BacktestAuditReport("INVALID", None,
                (AuditFinding("ARTIFACT_INTEGRITY", "INVALID", str(exc)),), 0, None)
        except (TypeError, UnicodeError) as exc:
            return BacktestAuditReport("INVALID", None,
                (AuditFinding("ARTIFACT_INTEGRITY", "INVALID", str(exc)),), 0, None)

        run = artifact.get("run", {})
        result = artifact.get("result", {})
        manifest = artifact.get("manifest", {})
        if not isinstance(run, dict) or not isinstance(result, dict) or not isinstance(manifest, dict):
            return BacktestAuditReport("INCONCLUSIVE", None,
                (AuditFinding("ARTIFACT_SCHEMA", "INCONCLUSIVE", "run, result or manifest section is missing/malformed"),),
                len(artifact.get("ledger_events", [])) if isinstance(artifact.get("ledger_events"), list) else 0,
                artifact_digest)
        if artifact.get("artifact_schema_version") != 1:
            findings.append(AuditFinding("ARTIFACT_SCHEMA_VERSION", "INCONCLUSIVE", "unsupported or missing artifact schema version"))
        for required_part in ("decisions", "executions", "ledger_events", "analytics",
                              "corporate_action_ledger_sha256", "data_classification"):
            if required_part not in artifact:
                findings.append(AuditFinding("ARTIFACT_COMPONENT_MISSING", "INCONCLUSIVE",
                    f"required artifact component {required_part!r} is missing"))
        run_id = run.get("run_id") if isinstance(run, dict) else None
        if not isinstance(run_id, str) or not run_id:
            findings.append(AuditFinding("RUN_ID", "INVALID", "run ID is missing"))
        if not isinstance(manifest, dict) or manifest.get("run_id") != run_id:
            findings.append(AuditFinding("MANIFEST_RUN_ID", "INVALID", "manifest run ID does not match run"))
        if run.get("config") != manifest.get("config") or run.get("mandate") != manifest.get("mandate"):
            findings.append(AuditFinding("RUN_INPUT_MISMATCH", "INVALID", "run config/mandate differ from the persisted manifest"))
        hashes = result.get("artifact_hashes", {}) if isinstance(result, dict) else {}
        if self._hash(manifest) != hashes.get("manifest"):
            findings.append(AuditFinding("MANIFEST_HASH", "INVALID", "manifest hash does not match the independently recomputed digest"))
        config = manifest.get("config", {}) if isinstance(manifest, dict) else {}
        expected_window = [day for day in config.get("calendar_sessions", [])
                           if config.get("start_session") <= day <= config.get("end_session")]
        if (config.get("start_session") != manifest.get("start_session")
                or config.get("end_session") != manifest.get("end_session")
                or expected_window != manifest.get("calendar_sessions")):
            findings.append(AuditFinding("RUN_CALENDAR", "INVALID", "manifest run window/calendar differs from configuration"))
        evaluated = result.get("sessions_evaluated")
        if (isinstance(evaluated, bool) or not isinstance(evaluated, int) or evaluated < 0
                or evaluated > len(expected_window)):
            findings.append(AuditFinding("SESSION_SUMMARY", "INVALID",
                "result sessions_evaluated is invalid or exceeds the pinned run calendar"))
        if manifest.get("sessions_evaluated") != evaluated:
            findings.append(AuditFinding("SESSION_SUMMARY", "INVALID",
                "result sessions_evaluated does not match the manifest run summary"))
        if self._hash(config) != manifest.get("configuration_sha256"):
            findings.append(AuditFinding("CONFIG_HASH", "INVALID", "configuration hash does not match the pinned configuration"))
        if manifest.get("data_hashes", {}) != config.get("data_hashes", {}):
            findings.append(AuditFinding("DATASET_HASH_INDEX", "INVALID", "manifest dataset hashes differ from the pinned configuration"))
        for key, digest in config.get("data_hashes", {}).items():
            if hashes.get(f"dataset:{key}") != digest:
                findings.append(AuditFinding("DATASET_HASH_PIN", "INVALID", f"dataset hash result index is inconsistent for {key!r}"))
        classification = manifest.get("data_classification")
        readiness = manifest.get("readiness")
        if classification in {"historical", "mixed"}:
            if not manifest.get("data_rights_confirmed") or not config.get("data_hashes"):
                findings.append(AuditFinding("HISTORICAL_RUN_GATE", "INVALID",
                    "historical/mixed run artifact lacks explicit rights confirmation or dataset hashes"))
            if result.get("status") not in {"BLOCKED", "FAILED"} and (not readiness or readiness.get("status") == "BLOCKED"):
                findings.append(AuditFinding("HISTORICAL_READINESS_GATE", "INVALID",
                    "historical/mixed simulation proceeded without a non-blocked readiness result"))
        corporate_actions = manifest.get("corporate_actions", [])
        action_hash = self._hash(corporate_actions)
        if action_hash != artifact.get("corporate_action_ledger_sha256") or action_hash != hashes.get("corporate_action_ledger"):
            findings.append(AuditFinding("ACTION_HASH", "INVALID", "corporate-action records do not match their independent digest"))
        for action in corporate_actions if isinstance(corporate_actions, list) else ():
            if action.get("event_id") != self._action_id(action):
                findings.append(AuditFinding("ACTION_ID", "INVALID", "sourced corporate-action identifier is inconsistent"))
        declared_event_hash = hashes.get("event_ledger")
        events = artifact.get("ledger_events")
        if not isinstance(events, list):
            events = []
            findings.append(AuditFinding("EVENTS_MISSING", "INCONCLUSIVE", "raw ledger event list is missing"))
        elif any(not isinstance(row, dict) for row in events):
            findings.append(AuditFinding("EVENT_SCHEMA", "INVALID", "raw ledger events must be JSON objects"))
            events = [row for row in events if isinstance(row, dict)]
        state, event_findings = self._reconstruct(events, manifest, run_id)
        findings.extend(event_findings)
        last_event_hash = events[-1].get("event_hash") if events else ZERO_HASH
        if declared_event_hash != last_event_hash or manifest.get("event_ledger_sha256") != last_event_hash:
            findings.append(AuditFinding("EVENT_ROOT_HASH", "INVALID", "artifact event-ledger root hash does not match the final event"))
        findings.extend(self._dataset_files(config, dataset_files))
        findings.extend(self._decisions_and_fills(artifact, manifest, events))
        findings.extend(self._benchmark_and_metrics(artifact, manifest, state))
        if isinstance(artifact.get("analytics"), dict):
            derived = {name: row.get("value") for name, row in artifact["analytics"].get("metrics", {}).items()}
            if artifact.get("result", {}).get("metrics") != derived:
                findings.append(AuditFinding("RESULT_METRIC_SUMMARY", "INVALID", "result summary metrics differ from detailed analytics records"))
        findings.append(AuditFinding("AUDIT_SCOPE", "INFO",
            "VALID means artifact, ledger and metric consistency checks passed; it does not establish data licensing, source truth or complete corporate-action coverage"))
        if artifact.get("result", {}).get("status") != manifest.get("status"):
            findings.append(AuditFinding("RUN_STATUS_MISMATCH", "INVALID", "result and manifest final statuses differ"))
        status = "INVALID" if any(item.severity == "INVALID" for item in findings) else (
            "INCONCLUSIVE" if any(item.severity == "INCONCLUSIVE" for item in findings) else "VALID")
        return BacktestAuditReport(status, run_id, tuple(findings), len(events), artifact_digest)

    @staticmethod
    def _hash(value: object) -> str:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False).encode("utf-8")
        return sha256(encoded).hexdigest()

    def _dataset_files(self, config: Mapping, supplied: Mapping[str, str | Path] | None) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        expected = config.get("data_hashes", {})
        if not isinstance(expected, dict) or not expected:
            return [AuditFinding("DATASET_HASHES_MISSING", "INCONCLUSIVE", "run has no pinned dataset hashes")]
        if supplied is None:
            return [AuditFinding("DATASET_FILES_NOT_REHASHED", "INCONCLUSIVE",
                "dataset digests are internally pinned, but raw/processed files were not supplied for rehashing")]
        for key, digest in expected.items():
            candidate = supplied.get(key)
            if candidate is None:
                findings.append(AuditFinding("DATASET_FILE_MISSING", "INCONCLUSIVE",
                    f"no file supplied to independently verify dataset hash {key!r}"))
                continue
            path = Path(candidate)
            if not path.is_file():
                findings.append(AuditFinding("DATASET_FILE_MISSING", "INCONCLUSIVE",
                    f"dataset file for {key!r} is missing: {path}"))
                continue
            actual = sha256(path.read_bytes()).hexdigest()
            if actual != digest:
                findings.append(AuditFinding("DATASET_HASH_MISMATCH", "INVALID",
                    f"dataset file hash differs from pinned digest for {key!r}"))
        return findings

    def _reconstruct(self, events: Sequence[Mapping], manifest: Mapping, run_id: str | None):
        findings: list[AuditFinding] = []
        cash = 0
        holdings: dict[str, int] = {}
        receivables: dict[str, int] = {}
        seen_ids: set[str] = set()
        seen_actions: set[str] = set()
        valuations: list[dict] = []
        previous_hash = ZERO_HASH
        previous_time: datetime | None = None
        previous_session: date | None = None
        cost = manifest.get("execution_assumptions", {})
        fee_bps = Decimal(str(cost.get("transaction_cost_bps", "NaN")))
        minimum_fee = int(cost.get("minimum_cost_paise", -1))
        action_by_id = {row.get("event_id"): row for row in manifest.get("corporate_actions", []) if row.get("event_id")}
        action_ids = {row.get("event_id") for row in manifest.get("corporate_actions", [])}
        for index, event in enumerate(events, 1):
            event_id = str(event.get("event_id", ""))
            kind = event.get("event_type")
            try:
                session = date.fromisoformat(event["session_date"])
                occurred = datetime.fromisoformat(event["occurred_at"])
                if occurred.tzinfo is None or occurred.utcoffset() is None:
                    raise ValueError("event timestamp is timezone-naive")
            except (KeyError, ValueError, TypeError) as exc:
                findings.append(AuditFinding("EVENT_TIMESTAMP", "INVALID", str(exc), event_id or None))
                continue
            if event.get("sequence") != index or event.get("previous_hash") != previous_hash or not event_id or event_id in seen_ids:
                findings.append(AuditFinding("EVENT_ORDER_OR_CHAIN", "INVALID",
                    "sequence, previous hash or unique event ID is invalid", event_id or None))
            if previous_time and (occurred < previous_time or session < previous_session):
                findings.append(AuditFinding("EVENT_CHRONOLOGY", "INVALID", "ledger event order is not chronological", event_id))
            body = {"sequence": event.get("sequence"), "event_id": event_id, "event_type": kind,
                    "session_date": session.isoformat(), "occurred_at": occurred.isoformat(),
                    "payload": event.get("payload", {}), "source": event.get("source"),
                    "provenance": event.get("provenance", {}), "previous_hash": event.get("previous_hash")}
            expected_hash = self._hash(body)
            if expected_hash != event.get("event_hash"):
                findings.append(AuditFinding("EVENT_HASH", "INVALID", "event hash failed independent recomputation", event_id))
            payload = event.get("payload", {})
            provenance = event.get("provenance", {})
            try:
                if kind == "FUNDING":
                    if index != 1 or cash or holdings or receivables:
                        raise ValueError("funding must be the first and only opening funding")
                    cash = self._positive_int(payload.get("amount_paise"), "initial capital")
                    if cash != manifest.get("initial_capital_paise"):
                        raise ValueError("funding does not match manifest initial capital")
                elif index == 1:
                    raise ValueError("first event must fund the run")
                elif kind == "TRADE":
                    iid = str(payload["instrument_id"])
                    quantity = self._positive_int(payload.get("quantity"), "trade quantity")
                    price = self._positive_int(payload.get("price_paise"), "execution price")
                    reference = self._positive_int(payload.get("reference_price_paise"), "reference price")
                    gross = quantity * price
                    if payload.get("gross_notional_paise") != gross:
                        raise ValueError("trade gross notional is inconsistent")
                    if payload.get("slippage_paise") != abs(gross - quantity * reference):
                        raise ValueError("trade slippage is inconsistent with execution/reference prices")
                    if not fee_bps.is_finite() or fee_bps < 0 or minimum_fee < 0:
                        raise ValueError("manifest omits a valid transaction-cost schedule")
                    expected_fee = max(self._round_half_up(Decimal(gross) * fee_bps / Decimal(10_000)), minimum_fee)
                    if payload.get("fee_paise") != expected_fee:
                        raise ValueError("trade fee differs from pinned fee schedule")
                    fee = self._nonnegative_int(payload.get("fee_paise"), "trade fee")
                    if payload.get("side") == "BUY":
                        if cash < gross + fee: raise ValueError("buy exceeds available cash")
                        cash -= gross + fee
                        holdings[iid] = holdings.get(iid, 0) + quantity
                    elif payload.get("side") == "SELL":
                        if holdings.get(iid, 0) < quantity: raise ValueError("sale exceeds reconstructed holdings")
                        cash += gross - fee
                        holdings[iid] -= quantity
                        if holdings[iid] == 0: del holdings[iid]
                    else:
                        raise ValueError("trade side is invalid")
                elif kind == "CASH_FLOW":
                    amount = payload.get("amount_paise")
                    if isinstance(amount, bool) or not isinstance(amount, int) or amount == 0 or cash + amount < 0:
                        raise ValueError("cash flow is invalid or exceeds cash")
                    cash += amount
                elif kind in {"BONUS", "SPLIT", "DEMERGER"}:
                    action_id = provenance.get("action_id")
                    action = action_by_id.get(action_id)
                    if not action or action_id in seen_actions:
                        raise ValueError("share action is missing from the sourced action ledger or applied more than once")
                    self._validate_action_timing(action, session, occurred, kind)
                    new, old = self._positive_int(payload.get("ratio_new"), "action numerator"), self._positive_int(payload.get("ratio_old"), "action denominator")
                    if (new, old) != (action.get("ratio_new"), action.get("ratio_old")):
                        raise ValueError("share-action ratio differs from sourced terms")
                    if kind == "DEMERGER":
                        parent = str(payload.get("parent_instrument_id"))
                        iid = str(payload.get("instrument_id"))
                        if parent != action.get("instrument_id") or iid != action.get("child_instrument_id"):
                            raise ValueError("demerger parent/child IDs differ from sourced action")
                        base = holdings.get(parent, 0)
                        delta = base * new // old if base and base * new % old == 0 else 0
                        recorded = payload.get("quantity_added")
                    else:
                        iid = str(payload.get("instrument_id")); base = holdings.get(iid, 0)
                        result = base * new // old if base and base * new % old == 0 else 0
                        delta = result
                        if kind == "SPLIT": delta = result - base
                        recorded = payload.get("quantity_delta")
                    resulting = base + delta
                    if kind == "SPLIT":
                        resulting = base * new // old if base and base * new % old == 0 else 0
                    if base <= 0 or resulting <= 0 or (kind != "SPLIT" and delta <= 0) or recorded != delta:
                        raise ValueError("corporate-action share entitlement does not reconcile")
                    if kind == "BONUS": holdings[iid] = base + delta
                    elif kind == "SPLIT": holdings[iid] = base + delta
                    elif kind == "DEMERGER": holdings[iid] = holdings.get(iid, 0) + delta
                    seen_actions.add(action_id)
                elif kind == "DIVIDEND_ENTITLEMENT":
                    action_id = provenance.get("action_id"); action = action_by_id.get(action_id)
                    if not action or action_id in seen_actions or action.get("action_type") != "DIVIDEND":
                        raise ValueError("dividend entitlement does not map to one sourced dividend")
                    if session.isoformat() != action.get("record_date"):
                        raise ValueError("dividend entitlement is outside the sourced record date")
                    self._validate_action_timing(action, session, occurred, kind)
                    iid = action["instrument_id"]; quantity = holdings.get(iid, 0)
                    amount = quantity * int(action.get("cash_per_share_paise") or 0)
                    if quantity <= 0 or payload.get("quantity") != quantity or payload.get("amount_paise") != amount:
                        raise ValueError("dividend entitlement amount does not reconcile to record-date holdings")
                    receivables[action_id] = amount
                    seen_actions.add(action_id)
                elif kind == "DIVIDEND_PAYMENT":
                    action_id = provenance.get("action_id"); action = action_by_id.get(action_id)
                    amount = receivables.get(action_id)
                    if not action or amount is None or action.get("payment_date") != session.isoformat() or payload.get("amount_paise") != amount:
                        raise ValueError("dividend payment has no matching sourced entitlement")
                    if datetime.fromisoformat(action["available_at"]) > occurred:
                        raise ValueError("dividend payment precedes action availability")
                    cash += amount; del receivables[action_id]
                elif kind == "ACTION_NOOP":
                    action_id = provenance.get("action_id") or payload.get("action_id")
                    if action_id not in action_ids:
                        raise ValueError("action no-op is not linked to a sourced event")
                    action = action_by_id[action_id]
                    expected_date = action.get("record_date") if action.get("action_type") == "DIVIDEND" else action.get("effective_date")
                    if expected_date != session.isoformat() or datetime.fromisoformat(action["available_at"]) > occurred:
                        raise ValueError("action no-op has invalid date or availability provenance")
                elif kind == "VALUATION":
                    marks = payload.get("marks_paise", {})
                    if set(marks) != set(holdings): raise ValueError("valuation marks do not exactly cover holdings")
                    values = {iid: holdings[iid] * self._positive_int(mark, f"mark {iid}") for iid, mark in marks.items()}
                    market_value = sum(values.values()); receivable_value = sum(receivables.values())
                    nav = cash + market_value + receivable_value
                    if (payload.get("cash_paise") != cash or payload.get("market_value_paise") != market_value
                            or payload.get("receivables_paise") != receivable_value or payload.get("nav_paise") != nav
                            or payload.get("position_values_paise") != values):
                        raise ValueError("daily NAV does not reconcile to reconstructed ledger state")
                    bar_rows = payload.get("bars", {})
                    for iid, bar in bar_rows.items():
                        observed = datetime.fromisoformat(bar["observed_at"]); available = datetime.fromisoformat(bar["available_at"])
                        if observed.tzinfo is None or available.tzinfo is None or observed > occurred or available > occurred:
                            raise ValueError("valuation uses a bar unavailable at its recorded valuation time")
                        if len(str(bar.get("raw_file_sha256", ""))) != 64 or not bar.get("source"):
                            raise ValueError("valuation bar lacks raw-file hash or source provenance")
                    valuations.append({"status": "AVAILABLE", "session_date": session.isoformat(), "cash_paise": cash,
                        "market_value_paise": market_value, "receivables_paise": receivable_value, "nav_paise": nav})
                elif kind == "VALUATION_UNAVAILABLE":
                    if (payload.get("cash_paise") != cash or payload.get("receivables_paise") != sum(receivables.values())
                            or payload.get("positions") != holdings):
                        raise ValueError("unavailable valuation does not match reconstructed ledger state")
                    valuations.append({"status": "UNAVAILABLE", "session_date": session.isoformat(), "nav_paise": None,
                        "cash_paise": cash, "market_value_paise": None, "receivables_paise": sum(receivables.values())})
                else:
                    raise ValueError(f"unsupported raw ledger event type {kind!r}")
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                findings.append(AuditFinding("ECONOMIC_RECONCILIATION", "INVALID", str(exc), event_id or None))
            if run_id and provenance.get("run_id") and provenance.get("run_id") != run_id:
                findings.append(AuditFinding("EVENT_RUN_ID", "INVALID", "event provenance run ID mismatch", event_id))
            seen_ids.add(event_id); previous_hash = str(event.get("event_hash", ""))
            previous_time, previous_session = occurred, session
        if not events:
            findings.append(AuditFinding("LEDGER_EMPTY", "INCONCLUSIVE", "ledger has no events to reconstruct"))
        return {"cash_paise": cash, "holdings": holdings, "receivables": receivables,
                "valuations": valuations}, findings

    @staticmethod
    def _validate_action_timing(action: Mapping, session: date, occurred: datetime, kind: str) -> None:
        available = datetime.fromisoformat(action["available_at"])
        if available.tzinfo is None or available > occurred:
            raise ValueError("corporate action was not available by its ledger event time")
        expected = action.get("record_date") if kind == "DIVIDEND_ENTITLEMENT" else action.get("effective_date")
        if expected != session.isoformat():
            raise ValueError("corporate action was applied outside its effective/record date")

    @staticmethod
    def _action_id(action: Mapping) -> str:
        keys = ("instrument_id", "action_type", "effective_date", "available_at", "ratio_new", "ratio_old",
                "cash_per_share_paise", "source_url", "source_note", "child_instrument_id", "record_date", "payment_date")
        payload = {key: action.get(key) for key in keys}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return sha256(encoded.encode("utf-8")).hexdigest()

    def _decisions_and_fills(self, artifact: Mapping, manifest: Mapping, events: Sequence[Mapping]) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        decisions = artifact.get("decisions", [])
        execution_batches = artifact.get("executions", [])
        config = manifest.get("config", {})
        calendar = [date.fromisoformat(item) for item in config.get("calendar_sessions", [])]
        timezone = ZoneInfo(config.get("exchange_timezone", "Asia/Kolkata"))
        cost = manifest.get("execution_assumptions", {})
        opens = cost.get("open_time")
        if not isinstance(decisions, list) or not isinstance(execution_batches, list):
            return [AuditFinding("DECISION_OR_EXECUTION_MISSING", "INCONCLUSIVE", "decision/execution records are absent")]
        decisions_by_proposal: dict[str, Mapping] = {}
        for decision in decisions:
            if not isinstance(decision, dict):
                findings.append(AuditFinding("DECISION_SCHEMA", "INVALID", "decision record is not an object"))
                continue
            stamp = decision.get("decision_timestamp")
            try:
                as_of = datetime.fromisoformat(stamp)
                session = date.fromisoformat(decision["decision_session"])
                if as_of.tzinfo is None or session != as_of.astimezone(timezone).date():
                    raise ValueError("decision timestamp is naive or mismatches decision session")
            except (KeyError, TypeError, ValueError) as exc:
                findings.append(AuditFinding("DECISION_TIMESTAMP", "INVALID", str(exc)))
                continue
            snapshot = decision.get("snapshot", {})
            if snapshot.get("valuation_timestamp") and datetime.fromisoformat(snapshot["valuation_timestamp"]) > as_of:
                findings.append(AuditFinding("DECISION_SNAPSHOT_TIME", "INVALID", "snapshot is dated after the decision"))
            for observation in (*decision.get("market_observations", []), *decision.get("compliance_observations", [])):
                try:
                    observed = datetime.fromisoformat(observation["observed_at"])
                    available = datetime.fromisoformat(observation["available_at"]) if observation.get("available_at") else None
                    if observed.tzinfo is None or observed > as_of or available is None or available.tzinfo is None or available > as_of:
                        raise ValueError("decision observation was future-dated or has unknown/future availability")
                    if observed.astimezone(timezone).date() > session:
                        raise ValueError("decision observation belongs to a future session")
                except (KeyError, TypeError, ValueError) as exc:
                    findings.append(AuditFinding("DECISION_DATA_CUTOFF", "INVALID", str(exc)))
            proposal = decision.get("proposal")
            compliance = decision.get("compliance")
            frozen = decision.get("frozen_orders", [])
            if decision.get("availability_assumption_version") != config.get("availability_assumption_version"):
                findings.append(AuditFinding("AVAILABILITY_ASSUMPTION", "INVALID", "decision uses a different availability assumption version"))
            if decision.get("status") == "READY":
                if not proposal or not compliance or not compliance.get("allowed"):
                    findings.append(AuditFinding("PRETRADE_COMPLIANCE", "INVALID", "ready decision lacks an allowed compliance result"))
                if proposal and proposal.get("expected_snapshot_version") != snapshot.get("version"):
                    findings.append(AuditFinding("PROPOSAL_VERSION", "INVALID", "proposal is not bound to its run snapshot"))
                if any(row.get("expected_snapshot_version") != snapshot.get("version") for row in frozen):
                    findings.append(AuditFinding("ORDER_VERSION", "INVALID", "frozen order snapshot version mismatch"))
                proposed = {row.get("order_id"): row for row in proposal.get("orders", [])} if proposal else {}
                for frozen_row in frozen:
                    order = frozen_row.get("order", {})
                    proposed_order = proposed.get(order.get("order_id"))
                    if (not proposed_order or any(order.get(key) != proposed_order.get(key)
                            for key in ("instrument_id", "side", "quantity"))
                            or frozen_row.get("proposal_id") != proposal.get("proposal_id")
                            or frozen_row.get("decision_timestamp") != stamp):
                        findings.append(AuditFinding("FROZEN_ORDER_TERMS", "INVALID", "frozen order differs from its versioned proposal"))
            if proposal and proposal.get("proposal_id"):
                decisions_by_proposal[proposal["proposal_id"]] = decision

        trades = {event.get("event_id"): event for event in events if event.get("event_type") == "TRADE"}
        seen_order_outcomes: set[str] = set()
        for batch in execution_batches:
            if not isinstance(batch, dict):
                findings.append(AuditFinding("EXECUTION_SCHEMA", "INVALID", "execution record is not an object"))
                continue
            proposal_id = batch.get("proposal_id")
            decision = decisions_by_proposal.get(proposal_id)
            expected_orders = {}
            if decision:
                expected_orders = {row.get("order", {}).get("order_id"): row.get("order", {})
                                   for row in decision.get("frozen_orders", [])}
            for outcome in batch.get("outcomes", []):
                if not isinstance(outcome, dict):
                    findings.append(AuditFinding("OUTCOME_SCHEMA", "INVALID", "order outcome is not an object"))
                    continue
                order_id = outcome.get("order_id")
                if not order_id or order_id in seen_order_outcomes:
                    findings.append(AuditFinding("ORDER_DUPLICATE", "INVALID", "duplicate or missing order outcome", order_id))
                seen_order_outcomes.add(order_id)
                order = expected_orders.get(order_id)
                if decision and (not order or order.get("instrument_id") != outcome.get("instrument_id")
                        or order.get("side") != outcome.get("side")
                        or order.get("quantity") != outcome.get("requested_quantity")):
                    findings.append(AuditFinding("OUTCOME_ORDER_TERMS", "INVALID", "execution outcome differs from frozen order terms", order_id))
                filled = int(outcome.get("filled_quantity", 0))
                event_id = outcome.get("ledger_event_id")
                trade = trades.get(event_id)
                if filled:
                    if not trade:
                        findings.append(AuditFinding("FILL_EVENT_MISSING", "INVALID", "filled outcome has no raw ledger trade", order_id))
                        continue
                    p = trade.get("payload", {})
                    if (p.get("instrument_id") != outcome.get("instrument_id") or p.get("quantity") != filled
                            or p.get("price_paise") != outcome.get("execution_price_paise")
                            or p.get("fee_paise") != outcome.get("fee_paise")
                            or p.get("slippage_paise") != outcome.get("slippage_paise")):
                        findings.append(AuditFinding("FILL_RECONCILIATION", "INVALID", "fill outcome differs from raw trade event", order_id))
                    if not decision:
                        findings.append(AuditFinding("FILL_DECISION_MISSING", "INVALID", "fill is not bound to a recorded decision", order_id))
                    else:
                        decision_at = datetime.fromisoformat(decision["decision_timestamp"])
                        fill_at = datetime.fromisoformat(outcome["execution_timestamp"])
                        session = date.fromisoformat(outcome["execution_session"])
                        dsession = date.fromisoformat(decision["decision_session"])
                        later = next((day for day in calendar if day > dsession), None)
                        if fill_at.tzinfo is None or fill_at <= decision_at or session <= dsession or session != later:
                            findings.append(AuditFinding("EXECUTION_TIMING", "INVALID", "fill is not at the first later eligible session", order_id))
                        expected_open = datetime.combine(session, datetime.fromisoformat(f"{session.isoformat()}T{opens}").time(), timezone)
                        if fill_at != expected_open:
                            findings.append(AuditFinding("EXECUTION_OPEN_TIME", "INVALID", "execution timestamp differs from pinned exchange open", order_id))
                        opened = int(outcome.get("reference_open_paise") or 0)
                        price = int(outcome.get("execution_price_paise") or 0)
                        slip_bps = Decimal(str(cost.get("slippage_bps", "NaN")))
                        unit_slip = self._round_half_up(Decimal(opened) * slip_bps / Decimal(10_000)) if opened and slip_bps.is_finite() else -1
                        expected_price = opened + unit_slip if outcome.get("side") == "BUY" else max(1, opened - unit_slip)
                        if (not opened or outcome.get("reference_open_paise") != trade.get("payload", {}).get("reference_price_paise")
                                or price != expected_price or outcome.get("side") != trade.get("payload", {}).get("side")):
                            findings.append(AuditFinding("FILL_PRICE_OR_SLIPPAGE", "INVALID", "fill price/side does not reconcile to pinned open and slippage schedule", order_id))
                    batch_compliance = batch.get("post_trade_compliance")
                    if not batch_compliance or not batch_compliance.get("allowed"):
                        findings.append(AuditFinding("POSTTRADE_COMPLIANCE", "INVALID", "fill lacks a passing post-trade compliance record", order_id))
                elif trade:
                    findings.append(AuditFinding("REJECTED_ORDER_MUTATION", "INVALID", "unfilled/rejected outcome has a ledger trade", order_id))
        return findings

    def _benchmark_and_metrics(self, artifact: Mapping, manifest: Mapping, state: Mapping) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        analytics = artifact.get("analytics")
        if analytics is None:
            if artifact.get("result", {}).get("status") == "COMPLETED":
                findings.append(AuditFinding("ANALYTICS_MISSING", "INVALID", "completed run has no analytics output"))
            return findings
        config = manifest.get("config", {})
        sessions = [date.fromisoformat(d) for d in config.get("calendar_sessions", [])]
        index = {d: i for i, d in enumerate(sessions)}
        valuations = state["valuations"]
        available = [v for v in valuations if v["status"] == "AVAILABLE" and v["nav_paise"] and v["nav_paise"] > 0]
        flows: dict[date, int] = {}
        fees = turnover = 0
        for event in artifact.get("ledger_events", []):
            d = date.fromisoformat(event["session_date"])
            if event.get("event_type") == "CASH_FLOW": flows[d] = flows.get(d, 0) + int(event["payload"]["amount_paise"])
            if event.get("event_type") == "TRADE":
                fees += int(event["payload"]["fee_paise"]) + int(event["payload"]["slippage_paise"])
                turnover += int(event["payload"]["gross_notional_paise"])
        path_ok = len(available) >= 2 and len(available) == len(valuations)
        path_ok = path_ok and all(index[date.fromisoformat(b["session_date"])] - index[date.fromisoformat(a["session_date"])] == 1 for a,b in zip(available, available[1:]))
        returns: list[tuple[date, float]] = []
        if path_ok:
            for prior, current in zip(available, available[1:]):
                d = date.fromisoformat(current["session_date"])
                flow = 0 if d == date.fromisoformat(available[-1]["session_date"]) else flows.get(d, 0)
                returns.append((d, (current["nav_paise"] - flow) / prior["nav_paise"] - 1))
        recorded_daily = analytics.get("daily_returns", [])
        if len(recorded_daily) != len(returns) or any(
                date.fromisoformat(row["session_date"]) != expected[0]
                or not isclose(float(row["value"]), expected[1], rel_tol=1e-10, abs_tol=1e-12)
                or int(row["external_flow_paise"]) != (0 if expected[0] == date.fromisoformat(available[-1]["session_date"]) else flows.get(expected[0], 0))
                for row, expected in zip(recorded_daily, returns)):
            findings.append(AuditFinding("DAILY_RETURN_PATH", "INVALID", "reported daily returns do not match reconstructed NAV and cash flows"))
        rvals = [x[1] for x in returns]
        analytics_config = manifest.get("analytics_config", {})
        per_year = int(analytics_config.get("sessions_per_year", 0))
        rf = float(analytics_config.get("risk_free_rate_annual", 0.0))
        mar = float(analytics_config.get("minimum_acceptable_return_annual", 0.0))
        confidence = float(analytics_config.get("var_confidence", 0.95))
        recomputed: dict[str, float | int | None] = {"daily_return_observations": len(rvals) if path_ok else None,
            "cumulative_return": self._product(rvals)-1 if path_ok else None,
            "time_weighted_return": self._product(rvals)-1 if path_ok else None,
            "total_transaction_costs_paise": fees, "turnover_paise": turnover}
        if path_ok and per_year > 0:
            span = (date.fromisoformat(available[-1]["session_date"]) - date.fromisoformat(available[0]["session_date"])).days
            twr = recomputed["time_weighted_return"]
            recomputed["cagr"] = (1+twr)**(365.25/span)-1 if span > 0 and 1+twr > 0 else None
            volatility = stdev(rvals)*sqrt(per_year) if len(rvals) >= 2 else None
            recomputed["annualized_volatility"] = volatility
            recomputed["sharpe_ratio"] = ((mean(rvals)-rf/per_year)/stdev(rvals)*sqrt(per_year)
                if len(rvals) >= 2 and stdev(rvals) > 0 else None)
            downside = [min(0.0, r-mar/per_year) for r in rvals]
            down_dev = sqrt(sum(x*x for x in downside)/len(downside))*sqrt(per_year) if len(rvals) >= 2 else None
            recomputed["sortino_ratio"] = ((mean(rvals)*per_year-mar)/down_dev if down_dev and down_dev > 0 else None)
            wealth=peak=1.0; peak_i=0; duration=maximum_duration=0; max_dd=0.0
            for i, r in enumerate(rvals, 1):
                wealth *= 1+r
                if wealth >= peak: peak,peak_i,duration=wealth,i,0
                else:
                    duration=i-peak_i; max_dd=max(max_dd,(peak-wealth)/peak); maximum_duration=max(maximum_duration,duration)
            recomputed["maximum_drawdown"]=max_dd; recomputed["maximum_drawdown_duration_sessions"]=maximum_duration
            if len(rvals) >= 2:
                losses=sorted(-r for r in rvals); q=max(0,min(len(losses)-1,ceil(len(losses)*confidence)-1))
                var=losses[q]; recomputed["historical_var"]=var; recomputed["historical_cvar"]=mean(x for x in losses if x>=var)
            else: recomputed["historical_var"]=recomputed["historical_cvar"]=None
            recomputed["xirr"] = self._xirr(available, artifact.get("ledger_events", []))

        benchmark_values: dict[str, dict[date, float]] = {"NIFTY:50:TRI": {}, "NIFTY:50:PR": {}}
        for observation in manifest.get("benchmark_observations", []):
            if not isinstance(observation, dict):
                findings.append(AuditFinding("BENCHMARK_SCHEMA", "INVALID", "benchmark observation is not an object"))
                continue
            iid=observation.get("instrument_id")
            if iid not in benchmark_values: continue
            try:
                observed=datetime.fromisoformat(observation["observed_at"]); avail=datetime.fromisoformat(observation["available_at"])
                if (observed.tzinfo is None or avail.tzinfo is None or observation.get("kind") != "historical"
                        or "synthetic" in observation.get("quality_flags", [])): continue
                rejected_flags = {"missing", "invalid", "stale", "duplicate", "source_unverified", "synthetic"}
                if (rejected_flags & set(observation.get("quality_flags", []))
                        or observation.get("currency") != "INDEX" or observation.get("unit") != "index_points"
                        or Decimal(str(observation.get("value", "0"))) <= 0):
                    continue
                end_session = date.fromisoformat(config["end_session"])
                decision_clock = datetime.fromisoformat(config["end_session"] + "T" + config["decision_time"])
                as_of = datetime.combine(end_session, decision_clock.timetz().replace(tzinfo=None),
                    ZoneInfo(config.get("exchange_timezone", "Asia/Kolkata")))
                if observed > as_of or avail > as_of: continue
                session=observed.astimezone(ZoneInfo("Asia/Kolkata")).date()
                if session not in index: continue
                if session in benchmark_values[iid]:
                    benchmark_values[iid].pop(session, None)
                else:
                    benchmark_values[iid][session]=float(Decimal(str(observation["value"])))
            except (KeyError, ValueError, TypeError, ArithmeticError): continue
        for iid, values in benchmark_values.items():
            b_returns={}
            for d,value in values.items():
                i=index[d]
                if i and sessions[i-1] in values: b_returns[d]=value/values[sessions[i-1]]-1
            expected_recorded={date.fromisoformat(row[0]):float(row[1]) for row in analytics.get("benchmark_returns",{}).get(iid,[])}
            if any(d not in b_returns or not isclose(value,b_returns[d],rel_tol=1e-10,abs_tol=1e-12) for d,value in expected_recorded.items()):
                findings.append(AuditFinding("BENCHMARK_RETURN_ALIGNMENT", "INVALID", f"recorded {iid} returns are not reproducible from eligible observations"))
            if set(expected_recorded) != set(b_returns):
                findings.append(AuditFinding("BENCHMARK_RETURN_COVERAGE", "INVALID", f"recorded {iid} return dates differ from exact eligible adjacency"))
            common=sorted({d for d,_ in returns} & set(b_returns)) if path_ok else []
            aligned=[(dict(returns)[d],b_returns[d]) for d in common]
            label="tri" if iid.endswith("TRI") else "pr"
            prefix=f"benchmark_{label}_return"
            if len(aligned)>=2:
                p=[x for x,_ in aligned]; b=[y for _,y in aligned]
                vb=stdev(b)**2
                beta=(sum((x-mean(p))*(y-mean(b)) for x,y in aligned)/(len(aligned)-1)/vb) if vb else None
                active=[x-y for x,y in aligned]; te=stdev(active)*sqrt(per_year) if per_year>0 else None
                ir=mean(active)*per_year/te if te else None
                recomputed[prefix]=self._product(b)-1
                recomputed[f"beta_{label}"]=beta
                recomputed[f"tracking_error_{label}"]=te
                recomputed[f"information_ratio_{label}"]=ir
            else:
                recomputed[prefix]=recomputed[f"beta_{label}"]=recomputed[f"tracking_error_{label}"]=recomputed[f"information_ratio_{label}"]=None

        recorded_metrics=analytics.get("metrics", {})
        coverage=manifest.get("action_coverage", {})
        actions_complete=all(bool(coverage.get(key, False)) for key in
            ("dividends_complete", "splits_complete", "bonuses_complete", "demergers_complete"))
        if not actions_complete:
            must_restrict=("cumulative_return", "time_weighted_return", "xirr", "cagr", "annualized_volatility",
                "sharpe_ratio", "sortino_ratio", "maximum_drawdown", "maximum_drawdown_duration_sessions",
                "historical_var", "historical_cvar", "benchmark_tri_return", "beta_tri",
                "tracking_error_tri", "information_ratio_tri")
            for name in must_restrict:
                metric=recorded_metrics.get(name, {})
                if metric.get("status") != "RESTRICTED" or metric.get("value") is not None:
                    findings.append(AuditFinding("ACTION_COVERAGE_METRIC_GATE", "INVALID",
                        f"{name} is not restricted despite incomplete corporate-action coverage"))
        for name in self._CORE_METRICS:
            metric=recorded_metrics.get(name)
            if not isinstance(metric, dict):
                findings.append(AuditFinding("METRIC_MISSING", "INVALID", f"analytics omitted required metric {name}")); continue
            status=metric.get("status"); value=metric.get("value")
            if status == "AVAILABLE":
                expected=recomputed.get(name)
                if expected is None or value is None or not isclose(float(value), float(expected), rel_tol=1e-8, abs_tol=1e-10):
                    findings.append(AuditFinding("METRIC_MISMATCH", "INVALID", f"reported {name} differs from independent recomputation"))
            elif status in {"UNAVAILABLE", "RESTRICTED"} and value is not None:
                findings.append(AuditFinding("METRIC_STATUS_VALUE", "INVALID", f"non-available {name} carries a numeric value"))
            elif status not in {"UNAVAILABLE", "RESTRICTED"}:
                findings.append(AuditFinding("METRIC_STATUS", "INVALID", f"{name} has unsupported status {status!r}"))
        run_status = artifact.get("result", {}).get("status")
        if run_status == "INCOMPLETE" and analytics is not None:
            findings.append(AuditFinding("INCOMPLETE_METRICS", "INVALID", "interrupted run reports final performance analytics"))
        if run_status == "COMPLETED" and analytics is None:
            findings.append(AuditFinding("COMPLETED_WITHOUT_METRICS", "INVALID", "completed run is missing performance analytics"))
        return findings

    @staticmethod
    def _positive_int(value, label: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0: raise ValueError(f"{label} must be positive integer")
        return value

    @staticmethod
    def _nonnegative_int(value, label: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0: raise ValueError(f"{label} must be non-negative integer")
        return value

    @staticmethod
    def _round_half_up(value: Decimal) -> int:
        return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    @staticmethod
    def _product(values: Sequence[float]) -> float:
        result=1.0
        for value in values: result *= 1+value
        return result

    @staticmethod
    def _xirr(valuations: Sequence[Mapping], events: Sequence[Mapping]) -> float | None:
        if len(valuations)<2: return None
        cashflows=[]
        opening=valuations[0]; terminal=valuations[-1]
        first_event=next((e for e in events if e.get("event_type")=="VALUATION" and e.get("session_date")==opening["session_date"]),None)
        last_event=next((e for e in events if e.get("event_type")=="VALUATION" and e.get("session_date")==terminal["session_date"]),None)
        if not first_event or not last_event: return None
        t0=datetime.fromisoformat(first_event["occurred_at"]); t1=datetime.fromisoformat(last_event["occurred_at"])
        cashflows.append((t0,-int(opening["nav_paise"])))
        for event in events:
            if event.get("event_type")!="CASH_FLOW": continue
            when=datetime.fromisoformat(event["occurred_at"])
            if t0 < when < t1:
                amount=int(event["payload"]["amount_paise"]); cashflows.append((when,-amount))
        cashflows.append((t1,int(terminal["nav_paise"])))
        if not any(a<0 for _,a in cashflows) or not any(a>0 for _,a in cashflows): return None
        def npv(rate): return sum(amount/(1+rate)**((when-t0).total_seconds()/86400/365.25) for when,amount in cashflows)
        lo,hi=-0.9999,10.0
        flo,fhi=npv(lo),npv(hi)
        if flo==0:return lo
        if fhi==0:return hi
        if flo*fhi>0:return None
        for _ in range(160):
            mid=(lo+hi)/2; fm=npv(mid)
            if abs(fm)<1e-12: return mid
            if flo*fm<=0: hi=mid; fhi=fm
            else: lo=mid; flo=fm
        return (lo+hi)/2

