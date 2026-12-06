"""Isolated integer-paise accounting and point-in-time corporate actions.

This ledger is scoped to one backtest run. It never reads or writes Phase 5's
authoritative account repository. Every state change is an immutable,
hash-linked event and replay validates both the chain and accounting rules.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo

from atlas.market_data.bars import OHLCBar
from atlas.market_data.corporate_actions import CorporateAction
from atlas.money import apply_ratio

IST = ZoneInfo("Asia/Kolkata")
ZERO_HASH = "0" * 64


class AccountingError(ValueError):
    """A ledger event or valuation cannot be reconciled safely."""


@dataclass(frozen=True)
class LedgerEvent:
    sequence: int
    event_id: str
    event_type: str
    session_date: date
    occurred_at: datetime
    payload: Mapping[str, object]
    source: str
    provenance: Mapping[str, str]
    previous_hash: str
    event_hash: str


@dataclass(frozen=True)
class NAVResult:
    status: str
    session_date: date
    cash_paise: int
    market_value_paise: int | None
    receivables_paise: int
    nav_paise: int | None
    positions: Mapping[str, int]
    position_values_paise: Mapping[str, int] | None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ActionCoverage:
    """Coverage assertions supplied by the data manifest, never inferred."""

    dividends_complete: bool = False
    splits_complete: bool = False
    bonuses_complete: bool = False
    demergers_complete: bool = False


@dataclass(frozen=True)
class EligibilityResult:
    status: str
    reasons: tuple[str, ...]


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _int(value: object, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def transaction_fee_paise(gross_notional_paise: int, transaction_cost_bps: Decimal,
                          minimum_fee_paise: int = 0) -> int:
    """Calculate a fee with ATLAS's Decimal half-up integer-paise convention."""
    _int(gross_notional_paise, "gross_notional_paise")
    _int(minimum_fee_paise, "minimum_fee_paise")
    if not isinstance(transaction_cost_bps, Decimal) or not transaction_cost_bps.is_finite() or transaction_cost_bps < 0:
        raise ValueError("transaction_cost_bps must be a finite non-negative Decimal")
    if gross_notional_paise == 0:
        return 0
    return max(apply_ratio(gross_notional_paise, transaction_cost_bps / Decimal(10_000)), minimum_fee_paise)


def corporate_action_id(action: CorporateAction) -> str:
    """Stable identifier derived from all sourced event terms and provenance."""
    payload = {
        "instrument_id": action.instrument_id, "action_type": action.action_type,
        "effective_date": action.effective_date.isoformat(), "available_at": action.available_at.isoformat(),
        "ratio_new": action.ratio_new, "ratio_old": action.ratio_old,
        "cash_per_share_paise": action.cash_per_share_paise, "source_url": action.source_url,
        "source_note": action.source_note, "child_instrument_id": action.child_instrument_id,
        "record_date": action.record_date.isoformat() if action.record_date else None,
        "payment_date": action.payment_date.isoformat() if action.payment_date else None,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def _action_time(session: date, available_at: datetime) -> datetime:
    session_start = datetime.combine(session, time.min, IST)
    return max(session_start, available_at)


def _ledger_action_time(events: tuple[LedgerEvent, ...], session: date, available_at: datetime) -> datetime:
    stamp = _action_time(session, available_at)
    return max(stamp, events[-1].occurred_at) if events else stamp


def check_accounting_eligibility(
    *,
    start_session: date,
    end_session: date,
    positions: Mapping[str, int],
    actions: Iterable[CorporateAction],
    coverage: ActionCoverage,
    as_of: datetime,
    require_complete_total_return: bool = True,
    child_price_instruments: frozenset[str] = frozenset(),
) -> EligibilityResult:
    """Fail closed when source coverage or required child marks are missing."""
    _aware(as_of, "as_of")
    if start_session > end_session:
        raise ValueError("start_session cannot be after end_session")
    known = tuple(action for action in actions if action.available_at <= as_of)
    reasons: list[str] = []
    coverage_gaps: list[str] = []
    if not coverage.dividends_complete:
        coverage_gaps.append("complete dividend history is unavailable")
    if not coverage.splits_complete:
        coverage_gaps.append("complete split history is unavailable")
    if not coverage.bonuses_complete:
        coverage_gaps.append("complete bonus history is unavailable")
    if not coverage.demergers_complete:
        coverage_gaps.append("complete demerger history is unavailable")
    if coverage_gaps:
        suffix = "total-return accounting is blocked" if require_complete_total_return else "total-return result is unavailable"
        reasons.extend(f"{gap}; {suffix}" for gap in coverage_gaps)
    structural_block = False
    if positions.get("NSEEQ:ITC", 0) > 0:
        for action in known:
            if (action.instrument_id == "NSEEQ:ITC" and action.action_type == "DEMERGER"
                    and start_session <= action.effective_date <= end_session):
                if not action.child_instrument_id or action.child_instrument_id not in child_price_instruments:
                    structural_block = True
                    reasons.append(
                        f"ITC holding crosses sourced demerger {corporate_action_id(action)[:12]}, "
                        f"but child prices for {action.child_instrument_id or 'unknown child'} are missing"
                    )
                if action.ratio_new is None or action.ratio_old is None:
                    structural_block = True
                    reasons.append("sourced ITC demerger record has no structured entitlement ratio")
    if reasons:
        status = "BLOCKED" if require_complete_total_return or structural_block else "UNAVAILABLE"
        return EligibilityResult(status, tuple(dict.fromkeys(reasons)))
    return EligibilityResult("ELIGIBLE", ())


def _event_hash(
    sequence: int, event_id: str, event_type: str, session_date: date, occurred_at: datetime,
    payload: Mapping[str, object], source: str, provenance: Mapping[str, str], previous_hash: str,
) -> str:
    body = {
        "sequence": sequence, "event_id": event_id, "event_type": event_type,
        "session_date": session_date.isoformat(), "occurred_at": occurred_at.isoformat(),
        "payload": _plain(payload), "source": source, "provenance": dict(provenance),
        "previous_hash": previous_hash,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _plain(value):
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value


def _derive(events: tuple[LedgerEvent, ...], *, verify_valuations: bool = True):
    cash = 0
    funded = False
    holdings: dict[str, int] = {}
    receivables: dict[str, int] = {}
    valuations: list[NAVResult] = []
    seen_ids: set[str] = set()
    previous = ZERO_HASH
    for sequence, event in enumerate(events, 1):
        if event.sequence != sequence or event.previous_hash != previous or event.event_id in seen_ids:
            raise AccountingError("ledger sequence, previous hash, or event ID is invalid")
        expected_hash = _event_hash(sequence, event.event_id, event.event_type, event.session_date,
                                    event.occurred_at, event.payload, event.source, event.provenance, previous)
        if expected_hash != event.event_hash:
            raise AccountingError("ledger event hash mismatch")
        seen_ids.add(event.event_id)
        data = event.payload
        kind = event.event_type
        if kind == "FUNDING":
            if funded or sequence != 1:
                raise AccountingError("initial funding must be the first and only funding event")
            cash = _int(data["amount_paise"], "amount_paise", minimum=1)
            funded = True
        elif not funded:
            raise AccountingError("ledger must be funded before other events")
        elif kind == "TRADE":
            iid, side = str(data["instrument_id"]), str(data["side"])
            quantity = _int(data["quantity"], "quantity", minimum=1)
            price = _int(data["price_paise"], "price_paise", minimum=1)
            fee = _int(data["fee_paise"], "fee_paise")
            gross = quantity * price
            if data.get("gross_notional_paise") != gross:
                raise AccountingError("trade gross notional does not reconcile")
            reference_price = _int(data.get("reference_price_paise", price), "reference_price_paise", minimum=1)
            expected_slippage = abs(gross - quantity * reference_price)
            if data.get("slippage_paise", 0) != expected_slippage:
                raise AccountingError("trade slippage does not reconcile to reference and execution prices")
            if side == "BUY":
                if cash < gross + fee:
                    raise AccountingError("buy would make cash negative")
                cash -= gross + fee
                holdings[iid] = holdings.get(iid, 0) + quantity
            elif side == "SELL":
                if holdings.get(iid, 0) < quantity:
                    raise AccountingError("sell exceeds available holdings")
                cash += gross - fee
                holdings[iid] -= quantity
                if holdings[iid] == 0:
                    del holdings[iid]
            else:
                raise AccountingError("trade side must be BUY or SELL")
        elif kind == "CASH_FLOW":
            amount = data["amount_paise"]
            if isinstance(amount, bool) or not isinstance(amount, int) or amount == 0:
                raise AccountingError("cash flow must be a non-zero integer-paise amount")
            if cash + amount < 0:
                raise AccountingError("cash flow would make available cash negative")
            cash += amount
        elif kind == "ACTION_NOOP":
            if not data.get("action_id") or not data.get("reason"):
                raise AccountingError("no-op action record requires source event ID and reason")
        elif kind in {"BONUS", "SPLIT", "DEMERGER"}:
            iid = str(data["instrument_id"])
            old_quantity = holdings.get(iid, 0)
            if kind in {"BONUS", "SPLIT"}:
                ratio_new = _int(data["ratio_new"], "ratio_new", minimum=1)
                ratio_old = _int(data["ratio_old"], "ratio_old", minimum=1)
                numerator = old_quantity * ratio_new
                if old_quantity == 0 or numerator % ratio_old:
                    raise AccountingError("share action has no exact whole-share entitlement")
                adjusted = old_quantity + numerator // ratio_old if kind == "BONUS" else numerator // ratio_old
                delta = adjusted - old_quantity
                recorded_delta = data.get("quantity_delta")
            else:
                parent = str(data["parent_instrument_id"])
                ratio_new = _int(data["ratio_new"], "ratio_new", minimum=1)
                ratio_old = _int(data["ratio_old"], "ratio_old", minimum=1)
                parent_quantity = holdings.get(parent, 0)
                numerator = parent_quantity * ratio_new
                if parent_quantity == 0 or numerator % ratio_old:
                    raise AccountingError("demerger has no exact whole-share entitlement")
                delta = numerator // ratio_old
                recorded_delta = data.get("quantity_added")
            if recorded_delta != delta:
                raise AccountingError("corporate-action quantity does not reconcile to sourced ratio")
            new_quantity = old_quantity + delta
            if new_quantity < 0:
                raise AccountingError("share action would create negative holdings")
            if new_quantity:
                holdings[iid] = new_quantity
            else:
                holdings.pop(iid, None)
        elif kind == "DIVIDEND_ENTITLEMENT":
            action_id = str(data["action_id"])
            amount = _int(data["amount_paise"], "amount_paise", minimum=1)
            quantity = _int(data["quantity"], "quantity", minimum=1)
            per_share = _int(data["cash_per_share_paise"], "cash_per_share_paise", minimum=1)
            if holdings.get(str(data["instrument_id"]), 0) != quantity or amount != quantity * per_share:
                raise AccountingError("dividend entitlement does not match record-date holdings or amount")
            if action_id in receivables:
                raise AccountingError("duplicate dividend entitlement")
            receivables[action_id] = amount
        elif kind == "DIVIDEND_PAYMENT":
            action_id = str(data["action_id"])
            amount = _int(data["amount_paise"], "amount_paise", minimum=1)
            if receivables.get(action_id) != amount:
                raise AccountingError("dividend payment does not match outstanding entitlement")
            cash += amount
            del receivables[action_id]
        elif kind == "VALUATION":
            marks = data["marks_paise"]
            if not isinstance(marks, Mapping) or set(marks) != set(holdings):
                raise AccountingError("valuation marks do not exactly cover current holdings")
            values = {iid: holdings[iid] * _int(mark, f"mark {iid}", minimum=1) for iid, mark in marks.items()}
            market_value = sum(values.values())
            receivable_total = sum(receivables.values())
            nav = cash + market_value + receivable_total
            if nav < 0:
                raise AccountingError("calculated NAV is negative")
            expected = data["nav_paise"]
            if (verify_valuations and (expected != nav or data.get("cash_paise") != cash
                    or data.get("market_value_paise") != market_value
                    or data.get("receivables_paise") != receivable_total
                    or dict(data.get("position_values_paise", {})) != values)):
                raise AccountingError(f"NAV reconciliation mismatch: expected {expected}, computed {nav}")
            valuations.append(NAVResult("AVAILABLE", event.session_date, cash, market_value,
                                         receivable_total, nav, MappingProxyType(dict(holdings)),
                                         MappingProxyType(values), ()))
        elif kind == "VALUATION_UNAVAILABLE":
            if (data.get("cash_paise") != cash or data.get("receivables_paise") != sum(receivables.values())
                    or dict(data.get("positions", {})) != holdings):
                raise AccountingError("unavailable valuation does not reconcile to current ledger state")
            reasons = data.get("reasons", ())
            valuations.append(NAVResult("UNAVAILABLE", event.session_date, cash, None, sum(receivables.values()),
                                         None, MappingProxyType(dict(holdings)), None, tuple(reasons)))
        else:
            raise AccountingError(f"unsupported ledger event type: {kind}")
        previous = event.event_hash
    if not funded:
        raise AccountingError("ledger has no initial funding")
    return cash, holdings, receivables, tuple(valuations)


class BacktestLedger:
    """Run-local ledger with validated append and deterministic replay."""

    def __init__(self, run_id: str, initial_capital_paise: int, *, funded_at: datetime):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be non-empty")
        _aware(funded_at, "funded_at")
        _int(initial_capital_paise, "initial_capital_paise", minimum=1)
        self.run_id = run_id
        self._events: tuple[LedgerEvent, ...] = ()
        self._append("funding", "FUNDING", funded_at.astimezone(IST).date(), funded_at,
                     {"amount_paise": initial_capital_paise},
                     "atlas.backtest", {"run_id": run_id})

    @property
    def events(self) -> tuple[LedgerEvent, ...]:
        return self._events

    @property
    def cash_paise(self) -> int:
        return _derive(self._events)[0]

    @property
    def holdings(self) -> Mapping[str, int]:
        return MappingProxyType(_derive(self._events)[1])

    @property
    def receivables_paise(self) -> int:
        return sum(_derive(self._events)[2].values())

    @property
    def valuations(self) -> tuple[NAVResult, ...]:
        return _derive(self._events)[3]

    @property
    def state_version(self) -> int:
        """Version of cash/positions/receivables; valuation-only events do not increment it."""
        non_mutating = {"FUNDING", "VALUATION", "VALUATION_UNAVAILABLE", "ACTION_NOOP"}
        return sum(event.event_type not in non_mutating for event in self._events)

    def _append(self, event_id: str, kind: str, session: date, occurred_at: datetime,
                payload: Mapping[str, object], source: str, provenance: Mapping[str, str]) -> LedgerEvent:
        _aware(occurred_at, "occurred_at")
        if not isinstance(session, date) or isinstance(session, datetime):
            raise TypeError("session_date must be a date")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id must be non-empty")
        if any(row.event_id == event_id for row in self._events):
            raise AccountingError(f"duplicate ledger event ID: {event_id}")
        if self._events and (session < self._events[-1].session_date or occurred_at < self._events[-1].occurred_at):
            raise AccountingError("ledger events must be appended in chronological order")
        if not isinstance(payload, Mapping) or not isinstance(provenance, Mapping):
            raise TypeError("payload and provenance must be mappings")
        payload_copy = json.loads(json.dumps(_plain(payload), sort_keys=True))
        provenance_copy = dict(provenance)
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in provenance_copy.items()):
            raise TypeError("provenance must map strings to strings")
        previous = self._events[-1].event_hash if self._events else ZERO_HASH
        sequence = len(self._events) + 1
        digest = _event_hash(sequence, event_id, kind, session, occurred_at, payload_copy,
                             source, provenance_copy, previous)
        entry = LedgerEvent(sequence, event_id, kind, session, occurred_at,
                            _freeze(payload_copy), source, MappingProxyType(provenance_copy), previous, digest)
        candidate = self._events + (entry,)
        _derive(candidate)
        self._events = candidate
        return entry

    def trade(self, *, event_id: str, session: date, occurred_at: datetime, instrument_id: str,
              side: str, quantity: int, price_paise: int, fee_paise: int = 0,
              slippage_paise: int = 0, reference_price_paise: int | None = None,
              source: str = "backtest.trade", provenance: Mapping[str, str] | None = None) -> LedgerEvent:
        if not instrument_id:
            raise ValueError("instrument_id must be non-empty")
        gross = _int(quantity, "quantity", minimum=1) * _int(price_paise, "price_paise", minimum=1)
        _int(fee_paise, "fee_paise")
        reference_price_paise = price_paise if reference_price_paise is None else reference_price_paise
        _int(reference_price_paise, "reference_price_paise", minimum=1)
        expected_slippage = abs(gross - quantity * reference_price_paise)
        if slippage_paise != expected_slippage:
            raise ValueError("slippage_paise must reconcile to reference and execution prices")
        return self._append(event_id, "TRADE", session, occurred_at,
                            {"instrument_id": instrument_id, "side": side, "quantity": quantity,
                             "price_paise": price_paise, "reference_price_paise": reference_price_paise,
                             "gross_notional_paise": gross, "fee_paise": fee_paise,
                             "slippage_paise": slippage_paise},
                            source, provenance or {})

    def cash_flow(self, *, event_id: str, session: date, occurred_at: datetime,
                  amount_paise: int, reason: str, provenance: Mapping[str, str] | None = None) -> LedgerEvent:
        """Record client cash movement; deposits are positive, withdrawals negative."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("cash-flow reason must be non-empty")
        if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise == 0:
            raise ValueError("amount_paise must be a non-zero integer")
        return self._append(event_id, "CASH_FLOW", session, occurred_at,
                            {"amount_paise": amount_paise, "reason": reason},
                            "backtest.external_cash_flow", provenance or {})

    def process_actions(self, actions: Iterable[CorporateAction], *, session: date,
                        as_of: datetime) -> tuple[LedgerEvent, ...]:
        """Apply events due on this supplied session and already public by ``as_of``.

        Call before trading and valuation for each supplied session in
        chronological order. Missed action dates fail closed; event timestamps
        mark application on-session and payloads retain source availability.
        """
        _aware(as_of, "as_of")
        if session > as_of.astimezone(IST).date():
            raise ValueError("cannot process an action on a future session")
        if self._events and as_of < self._events[-1].occurred_at:
            raise AccountingError("as_of precedes existing ledger state")
        actions = tuple(actions)
        ids = [corporate_action_id(action) for action in actions]
        action_keys = [(action.instrument_id, action.action_type, action.effective_date) for action in actions]
        if len(set(ids)) != len(ids) or len(set(action_keys)) != len(action_keys):
            raise AccountingError("duplicate corporate action event supplied")
        if any(not action.source_url.startswith("https://") or not action.source_note.strip() for action in actions):
            raise AccountingError("corporate actions require HTTPS source URL and provenance note")
        applied: list[LedgerEvent] = []
        existing = {event.event_id for event in self._events}
        for action, action_id in sorted(zip(actions, ids), key=lambda pair: (
            pair[0].effective_date, pair[0].instrument_id, pair[0].action_type, pair[1]
        )):
            if action.available_at > as_of:
                continue
            due = action.record_date or action.effective_date if action.action_type == "DIVIDEND" else action.effective_date
            stage_id = f"action:{action_id}"
            entitlement_id = f"{stage_id}:entitlement"
            applied_id = entitlement_id if action.action_type == "DIVIDEND" else stage_id
            should_apply = due == session
            if not should_apply and due < session and stage_id not in existing and action.action_type != "DIVIDEND":
                raise AccountingError(f"missed corporate-action effective session for {stage_id}")
            if action.action_type == "DIVIDEND" and due < session and f"{stage_id}:entitlement" not in existing:
                raise AccountingError(f"missed dividend entitlement session for {stage_id}")
            payment_id = f"{stage_id}:payment"
            if (action.action_type == "DIVIDEND" and action.payment_date is not None
                    and action.payment_date < session and f"{stage_id}:entitlement" in existing
                    and payment_id not in existing):
                raise AccountingError(f"missed dividend payment session for {stage_id}")
            if should_apply and applied_id not in existing:
                quantity = self.holdings.get(action.instrument_id, 0)
                if quantity == 0:
                    event = self._append(applied_id, "ACTION_NOOP", session,
                        _ledger_action_time(self._events, session, action.available_at),
                        {"action_id": action_id, "reason": "no eligible shares on entitlement/effective date"},
                        action.source_url, {"source_note": action.source_note, "action_id": action_id,
                                            "available_at": action.available_at.isoformat()})
                    applied.append(event)
                    existing.add(applied_id)
                    continue
                if action.action_type in {"BONUS", "SPLIT"}:
                    numerator = quantity * int(action.ratio_new or 0)
                    denominator = int(action.ratio_old or 0)
                    if denominator <= 0 or numerator % denominator:
                        raise AccountingError("fractional corporate-action entitlement is unsupported without sourced cash-in-lieu")
                    adjusted = numerator // denominator if action.action_type == "SPLIT" else quantity + numerator // denominator
                    delta = adjusted - quantity
                    if adjusted <= 0 or (delta <= 0 and action.action_type == "BONUS"):
                        raise AccountingError("corporate action produced an invalid integer holding")
                    event = self._append(stage_id, action.action_type, session,
                        _ledger_action_time(self._events, session, action.available_at),
                        {"instrument_id": action.instrument_id, "quantity_delta": delta,
                         "ratio_new": action.ratio_new, "ratio_old": action.ratio_old}, action.source_url,
                        {"source_note": action.source_note, "action_id": action_id,
                         "available_at": action.available_at.isoformat()})
                    applied.append(event)
                    existing.add(stage_id)
                elif action.action_type == "DIVIDEND":
                    amount = quantity * int(action.cash_per_share_paise or 0)
                    if amount <= 0:
                        raise AccountingError("dividend amount must be positive")
                    event = self._append(entitlement_id, "DIVIDEND_ENTITLEMENT", session,
                        _ledger_action_time(self._events, session, action.available_at), {"action_id": action_id, "instrument_id": action.instrument_id,
                        "quantity": quantity, "cash_per_share_paise": action.cash_per_share_paise,
                        "amount_paise": amount, "payment_date": action.payment_date.isoformat() if action.payment_date else None},
                        action.source_url, {"source_note": action.source_note, "action_id": action_id,
                                            "available_at": action.available_at.isoformat()})
                    applied.append(event)
                    existing.add(entitlement_id)
                elif action.action_type == "DEMERGER":
                    if action.ratio_new is None or action.ratio_old is None or not action.child_instrument_id:
                        raise AccountingError("demerger entitlement terms are incomplete; child holding cannot be invented")
                    numerator = quantity * action.ratio_new
                    if numerator % action.ratio_old:
                        raise AccountingError("fractional demerger entitlement requires sourced cash-in-lieu terms")
                    shares = numerator // action.ratio_old
                    if shares <= 0:
                        raise AccountingError("demerger produced no whole child shares")
                    event = self._append(stage_id, "DEMERGER", session,
                        _ledger_action_time(self._events, session, action.available_at),
                        {"instrument_id": action.child_instrument_id, "parent_instrument_id": action.instrument_id,
                         "quantity_added": shares, "ratio_new": action.ratio_new, "ratio_old": action.ratio_old},
                        action.source_url, {"source_note": action.source_note, "action_id": action_id,
                                            "available_at": action.available_at.isoformat()})
                    applied.append(event)
                    existing.add(stage_id)
            if (action.action_type == "DIVIDEND" and action.payment_date == session
                    and action.payment_date is not None and action.available_at <= as_of):
                entitlement = next((event for event in self._events if event.event_id == entitlement_id), None)
                if (entitlement is not None and entitlement.event_type == "DIVIDEND_ENTITLEMENT"
                        and payment_id not in existing):
                    amount = int(entitlement.payload["amount_paise"])
                    event = self._append(payment_id, "DIVIDEND_PAYMENT", session,
                        _ledger_action_time(self._events, session, action.available_at),
                        {"action_id": action_id, "amount_paise": amount}, action.source_url,
                        {"source_note": action.source_note, "action_id": action_id,
                         "available_at": action.available_at.isoformat()})
                    applied.append(event)
                    existing.add(payment_id)
        return tuple(applied)

    def value(self, *, session: date, as_of: datetime, bars: Iterable[OHLCBar]) -> NAVResult:
        """Record a NAV only when every holding has an eligible same-session close."""
        _aware(as_of, "as_of")
        if session > as_of.astimezone(IST).date():
            raise ValueError("valuation session cannot be in the future")
        if self._events and as_of < self._events[-1].occurred_at:
            raise AccountingError("as_of precedes existing ledger state")
        current = dict(self.holdings)
        if any(row.session_date == session and row.event_type in {"VALUATION", "VALUATION_UNAVAILABLE"}
               for row in self._events):
            raise AccountingError(f"duplicate NAV valuation for session {session}")
        eligible: dict[str, OHLCBar] = {}
        reasons: list[str] = []
        adjusted_mark_ids: set[str] = set()
        for bar in bars:
            if bar.session_date != session or bar.instrument_id not in current:
                continue
            if bar.observed_at > as_of or bar.available_at is None or bar.available_at > as_of:
                continue
            if bar.provenance.get("price_adjustment_status", "unadjusted") != "unadjusted":
                adjusted_mark_ids.add(bar.instrument_id)
                continue
            if bar.instrument_id in eligible:
                raise AccountingError(f"duplicate valuation bar for {bar.instrument_id} on {session}")
            eligible[bar.instrument_id] = bar
        missing = sorted(set(current) - set(eligible))
        if missing:
            reasons.append("missing eligible same-session close for: " + ", ".join(missing))
            if adjusted_mark_ids:
                reasons.append("adjusted prices cannot be combined with corporate-action ledger events: "
                               + ", ".join(sorted(adjusted_mark_ids)))
            payload = {"cash_paise": self.cash_paise, "receivables_paise": self.receivables_paise,
                       "positions": current, "reasons": reasons}
            self._append(f"valuation-unavailable:{session.isoformat()}", "VALUATION_UNAVAILABLE", session,
                         as_of, payload, "atlas.backtest.valuation",
                         {"run_id": self.run_id, "unavailable_mark_ids": ",".join(missing)})
            return self.valuations[-1]
        marks = {iid: eligible[iid].close_paise for iid in current}
        values = {iid: current[iid] * marks[iid] for iid in current}
        market_value = sum(values.values())
        receivables = self.receivables_paise
        nav = self.cash_paise + market_value + receivables
        payload = {"marks_paise": marks, "position_values_paise": values, "cash_paise": self.cash_paise,
                   "market_value_paise": market_value, "receivables_paise": receivables, "nav_paise": nav,
                   "bars": {iid: {"source": eligible[iid].source,
                                   "raw_file_sha256": eligible[iid].raw_file_sha256,
                                   "price_adjustment_status": eligible[iid].provenance.get("price_adjustment_status", "unadjusted"),
                                   "observed_at": eligible[iid].observed_at.isoformat(),
                                   "available_at": eligible[iid].available_at.isoformat()}
                            for iid in current}}
        self._append(f"valuation:{session.isoformat()}:{len(self.valuations)}", "VALUATION", session, as_of,
                     payload, "atlas.backtest.valuation", {"run_id": self.run_id})
        return self.valuations[-1]

    @classmethod
    def replay(cls, run_id: str, events: Iterable[LedgerEvent]) -> "BacktestLedger":
        """Reconstruct state and verify the append-only chain and NAV events."""
        rows = tuple(events)
        if not rows or rows[0].event_type != "FUNDING":
            raise AccountingError("replay requires initial funding as the first event")
        ledger = object.__new__(cls)
        ledger.run_id = run_id
        ledger._events = ()
        for event in rows:
            ledger._events = ledger._events + (event,)
            _derive(ledger._events)
        return ledger
