"""Small point-in-time corporate-action ledger; actions require source evidence.

For dividend rows, `effective_date` is the ex-date; optional record/payment dates
are stored separately so cash entitlement and receipt are not conflated. Share
adjustments are for analytical price continuity only. Portfolio accounting
must apply share quantity changes to raw prices, or use adjusted prices, never both.
Cash dividends remain separate investor cash flows. Demergers require child-security
prices and are not converted into a parent-only adjustment.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import csv
import hashlib
import json
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class CorporateAction:
    instrument_id: str
    action_type: str
    effective_date: date
    available_at: datetime
    ratio_new: int | None
    ratio_old: int | None
    cash_per_share_paise: int | None
    source_url: str
    source_note: str
    child_instrument_id: str | None = None
    record_date: date | None = None
    payment_date: date | None = None

    def __post_init__(self):
        if (not isinstance(self.available_at, datetime) or self.available_at.tzinfo is None
                or self.available_at.utcoffset() is None):
            raise ValueError("corporate-action availability timestamp must be timezone-aware")
        if self.action_type not in {"BONUS", "SPLIT", "DIVIDEND", "DEMERGER"}:
            raise ValueError(f"unsupported corporate action type: {self.action_type}")
        if self.action_type in {"BONUS", "SPLIT"} and (not self.ratio_new or not self.ratio_old):
            raise ValueError("bonus/split requires positive new:old share ratio")
        if self.action_type == "DIVIDEND" and (self.cash_per_share_paise is None or self.cash_per_share_paise <= 0):
            raise ValueError("dividend requires a positive integer paise per-share amount")
        if self.action_type == "DEMERGER" and not self.child_instrument_id:
            raise ValueError("demerger requires child instrument ID")


def load_actions(path: str | Path) -> tuple[CorporateAction, ...]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return tuple(CorporateAction(
        instrument_id=row["instrument_id"], action_type=row["action_type"],
        effective_date=date.fromisoformat(row["effective_date"]),
        available_at=datetime.fromisoformat(row["available_at"]),
        ratio_new=row.get("ratio_new"), ratio_old=row.get("ratio_old"),
        cash_per_share_paise=row.get("cash_per_share_paise"), source_url=row["source_url"],
        source_note=row["source_note"], child_instrument_id=row.get("child_instrument_id"),
        record_date=date.fromisoformat(row["record_date"]) if row.get("record_date") else None,
        payment_date=date.fromisoformat(row["payment_date"]) if row.get("payment_date") else None) for row in payload["actions"])


def actions_known_as_of(actions: Iterable[CorporateAction], as_of: datetime) -> tuple[CorporateAction, ...]:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    return tuple(sorted((action for action in actions if action.available_at <= as_of), key=lambda a: (a.effective_date, a.instrument_id, a.action_type)))


def historical_share_price_factor(actions: Iterable[CorporateAction], instrument_id: str, price_date: date, as_of: datetime) -> Decimal:
    """Factor to multiply an old price by; only public known bonuses/splits apply."""
    factor = Decimal(1)
    for action in actions_known_as_of(actions, as_of):
        action_local_date = as_of.astimezone(action.available_at.tzinfo).date()
        if action.instrument_id == instrument_id and action.action_type in {"BONUS", "SPLIT"} and price_date < action.effective_date <= action_local_date:
            denominator = action.ratio_old + action.ratio_new if action.action_type == "BONUS" else action.ratio_new
            factor *= Decimal(action.ratio_old) / Decimal(denominator)
    return factor


def import_action_csv(source_path: str | Path, destination: str | Path) -> Path:
    """Validate and retain explicitly supplied event rows, requiring full provenance."""
    source = Path(source_path); result = []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"instrument_id", "action_type", "effective_date", "available_at", "source_url", "source_note"}
        if not reader.fieldnames or not required.issubset({x.strip() for x in reader.fieldnames}):
            raise ValueError("corporate-action CSV requires: " + ", ".join(sorted(required)))
        seen = set()
        for number, raw in enumerate(reader, 2):
            row = {k.strip(): (v or "").strip() for k, v in raw.items() if k is not None}
            event = CorporateAction(row["instrument_id"], row["action_type"].upper(), date.fromisoformat(row["effective_date"]),
                datetime.fromisoformat(row["available_at"]), int(row["ratio_new"]) if row.get("ratio_new") else None,
                int(row["ratio_old"]) if row.get("ratio_old") else None,
                int(row["cash_per_share_paise"]) if row.get("cash_per_share_paise") else None,
                row["source_url"], row["source_note"], row.get("child_instrument_id") or None,
                date.fromisoformat(row["record_date"]) if row.get("record_date") else None,
                date.fromisoformat(row["payment_date"]) if row.get("payment_date") else None)
            if not event.source_url.startswith("https://") or not event.source_note:
                raise ValueError(f"row {number}: source URL and evidence note are required")
            identity = (event.instrument_id, event.action_type, event.effective_date, event.available_at)
            if identity in seen: raise ValueError(f"row {number}: duplicate corporate action")
            seen.add(identity)
            result.append(event)
    target = Path(destination); target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"source_file": source.name, "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_size_bytes": source.stat().st_size, "record_count": len(result), "actions": [
        {"instrument_id": x.instrument_id, "action_type": x.action_type, "effective_date": x.effective_date.isoformat(),
         "available_at": x.available_at.isoformat(), "ratio_new": x.ratio_new, "ratio_old": x.ratio_old,
         "cash_per_share_paise": x.cash_per_share_paise, "source_url": x.source_url, "source_note": x.source_note,
         "child_instrument_id": x.child_instrument_id, "record_date": x.record_date.isoformat() if x.record_date else None,
         "payment_date": x.payment_date.isoformat() if x.payment_date else None} for x in result]}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target
