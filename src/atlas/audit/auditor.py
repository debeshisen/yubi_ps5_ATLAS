"""Independent ledger reconstruction and accounting audit; never calls repository verifier."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Mapping
from types import MappingProxyType
from uuid import uuid4


GENESIS="0"*64
EVENT_FIELDS=("client_id","client_seq","event_id","event_type","proposal_id","order_id","timestamp","trading_session","instrument_id","side","quantity","execution_price_paise","gross_notional_paise","fees_paise","slippage_paise","cash_movement_paise","resulting_version","previous_event_hash","payload_json")


@dataclass(frozen=True)
class AuditFinding:
    finding_id: str
    severity: str
    client_id: str
    event_id: str | None
    order_id: str | None
    expected_state: str
    actual_state: str
    explanation: str
    recommended_investigation: str


@dataclass(frozen=True)
class AuditReport:
    audit_id: str
    client_id: str
    audit_timestamp: datetime
    ledger_event_count: int
    first_event_id: str | None
    last_event_id: str | None
    hash_chain_valid: bool | None
    reconstructed_cash_paise: int | None
    reconstructed_positions: Mapping[str,int] | None
    reconstructed_version: int | None
    persisted_cash_paise: int | None
    persisted_positions: Mapping[str,int] | None
    persisted_version: int | None
    cash_reconciled: bool | None
    holdings_reconciled: bool | None
    version_reconciled: bool | None
    findings: tuple[AuditFinding,...]
    status: str
    fill_history: tuple[Mapping[str,object],...] = ()
    turnover_events: tuple[Mapping[str,object],...] = ()
    reconstructed_turnover_paise: int = 0

    def __post_init__(self):
        if self.reconstructed_positions is not None:
            object.__setattr__(self,"reconstructed_positions",MappingProxyType(dict(self.reconstructed_positions)))
        if self.persisted_positions is not None:
            object.__setattr__(self,"persisted_positions",MappingProxyType(dict(self.persisted_positions)))
        object.__setattr__(self,"fill_history",tuple(MappingProxyType(dict(item)) for item in self.fill_history))
        object.__setattr__(self,"turnover_events",tuple(MappingProxyType(dict(item)) for item in self.turnover_events))


class PortfolioAuditor:
    """Read SQLite independently, rebuild economics from ledger and compare account rows."""

    def __init__(self, database_path: str, *, turnover_window_sessions: int = 252,
                 maximum_position_quantity: int = 100_000_000):
        self.database_path=str(database_path)
        if isinstance(turnover_window_sessions,bool) or not isinstance(turnover_window_sessions,int) or turnover_window_sessions<=0:
            raise ValueError("turnover_window_sessions must be a positive integer")
        self.turnover_window_sessions=turnover_window_sessions
        if isinstance(maximum_position_quantity,bool) or not isinstance(maximum_position_quantity,int) or maximum_position_quantity<=0:
            raise ValueError("maximum_position_quantity must be a positive integer")
        self.maximum_position_quantity=maximum_position_quantity

    def audit_client(self, client_id: str, *, instruments=None, audit_timestamp=None) -> AuditReport:
        now=audit_timestamp or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None: raise ValueError("audit timestamp must be timezone-aware")
        findings=[]
        try:
            connection=self._readonly_connection()
            connection.row_factory=sqlite3.Row
            connection.execute("BEGIN")
        except sqlite3.Error as exc:
            return self._inconclusive(client_id,now,f"cannot open audit database read-only: {exc}")
        try:
            try:
                account=connection.execute("SELECT * FROM accounts WHERE client_id=?",(client_id,)).fetchone()
                rows=connection.execute("SELECT * FROM ledger_events WHERE client_id=? ORDER BY client_seq",(client_id,)).fetchall()
                turnover=connection.execute("SELECT * FROM turnover_events WHERE client_id=?",(client_id,)).fetchall()
                reservations=connection.execute("SELECT * FROM turnover_reservations WHERE client_id=?",(client_id,)).fetchall()
                orders=connection.execute("SELECT * FROM order_records WHERE client_id=?",(client_id,)).fetchall()
                proposals=connection.execute("SELECT * FROM proposal_records WHERE client_id=?",(client_id,)).fetchall()
            except sqlite3.Error as exc:
                return self._inconclusive(client_id,now,f"required audit table or column unavailable: {exc}")
        finally: connection.close()
        if account is None: return self._inconclusive(client_id,now,"account row is unavailable")
        if not rows: return self._inconclusive(client_id,now,"ledger event history is unavailable")
        if instruments is None:
            findings.append(self._finding(client_id,None,"INSTRUMENT-METADATA-MISSING","INCONCLUSIVE","instrument metadata for every fill","not supplied","Supply the applicable instrument definitions to verify fill identity, currency, category and lot sizes."))
        previous=GENESIS; chain_ok=True; seen_events=set(); seen_fills=set(); cash=0; positions={}; version=None; last_update=None; fill_ids=set(); referenced_orders=set(); turnover_by_order={}; fill_batch_versions={}
        for expected_seq,row in enumerate(rows,1):
            if row["client_seq"]!=expected_seq:
                chain_ok=False; findings.append(self._finding(client_id,row,"LEDGER-SEQUENCE","INVALID",str(expected_seq),str(row["client_seq"]),"Investigate event deletion or reordering; do not rewrite history."))
            if row["previous_event_hash"]!=previous:
                chain_ok=False; findings.append(self._finding(client_id,row,"LEDGER-PREV-HASH","INVALID",previous,row["previous_event_hash"],"Investigate ledger chain continuity and storage integrity."))
            raw={key:row[key] for key in EVENT_FIELDS}
            digest=hashlib.sha256(json.dumps(raw,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            if digest!=row["current_event_hash"]:
                chain_ok=False; findings.append(self._finding(client_id,row,"LEDGER-EVENT-HASH","INVALID",digest,row["current_event_hash"],"Investigate unexpected event content alteration."))
            previous=row["current_event_hash"]
            if row["event_id"] in seen_events:
                findings.append(self._finding(client_id,row,"DUPLICATE-EVENT","INVALID","unique event ID",row["event_id"],"Investigate duplicate event insertion."))
            seen_events.add(row["event_id"])
            kind=row["event_type"]
            known_events={"INITIAL_FUNDING","CASH_FLOW","FILL","PROPOSAL_REJECTED","IDEMPOTENCY_CONFLICT","TURNOVER_RESERVED","TURNOVER_RESERVATION_RELEASED","TURNOVER_RESERVATION_EXPIRED","RESIDUAL_CANCELLED","BROKER_REJECTED","POST_TRADE_REJECTED","EXECUTION_FAILURE"}
            if kind not in known_events:
                findings.append(self._finding(client_id,row,"UNKNOWN-EVENT-TYPE","INVALID",str(sorted(known_events)),str(kind),"Determine which component wrote this event and whether it changes economic state."))
            if kind=="INITIAL_FUNDING":
                if expected_seq!=1:
                    findings.append(self._finding(client_id,row,"INITIAL-FUNDING-ORDER","INVALID","first ledger event","funding occurs later","Investigate incomplete ledger history before initial account funding."))
                cash+=row["cash_movement_paise"]
                payload=self._json_object(row["payload_json"])
                if payload.get("initial_capital_paise")!=row["cash_movement_paise"]:
                    findings.append(self._finding(client_id,row,"FUNDING-ARITHMETIC","INVALID",str(row["cash_movement_paise"]),str(payload.get("initial_capital_paise")),"Review initial funding event and account opening record."))
                if row["cash_movement_paise"]!=account["initial_capital_paise"]:
                    findings.append(self._finding(client_id,row,"INITIAL-CAPITAL-RECONCILIATION","INVALID",str(account["initial_capital_paise"]),str(row["cash_movement_paise"]),"Compare initial capital with account opening mandate."))
                if row["resulting_version"]!=0:
                    findings.append(self._finding(client_id,row,"INITIAL-VERSION","INVALID","0",str(row["resulting_version"]),"Review initial account version."))
                version=row["resulting_version"]
            elif kind=="CASH_FLOW":
                expected_version=(version or 0)+1
                if row["resulting_version"]!=expected_version:
                    findings.append(self._finding(client_id,row,"CASH-FLOW-VERSION","INVALID",str(expected_version),str(row["resulting_version"]),"Reconcile cash-flow version increment."))
                amount=self._json_object(row["payload_json"]).get("amount_paise")
                if amount!=row["cash_movement_paise"]:
                    findings.append(self._finding(client_id,row,"CASH-FLOW-ARITHMETIC","INVALID",str(row["cash_movement_paise"]),str(amount),"Review external cash-flow payload and ledger cash movement."))
                cash+=row["cash_movement_paise"]; version=row["resulting_version"]
            elif kind=="FILL":
                expected_version=fill_batch_versions.get(row["proposal_id"])
                if expected_version is None:
                    expected_version=(version or 0)+1
                    fill_batch_versions[row["proposal_id"]]=expected_version
                if row["resulting_version"]!=expected_version:
                    findings.append(self._finding(client_id,row,"FILL-VERSION","INVALID",str(expected_version),str(row["resulting_version"]),"Reconcile committed batch version across all fills."))
                order=row["order_id"]
                if order in seen_fills:
                    findings.append(self._finding(client_id,row,"DUPLICATE-FILL","INVALID","one fill per order",str(order),"Investigate duplicate execution records and broker reconciliation."))
                seen_fills.add(order); fill_ids.add(order); referenced_orders.add(order)
                qty=row["quantity"]; price=row["execution_price_paise"]; gross=row["gross_notional_paise"]; fees=row["fees_paise"]; slip=row["slippage_paise"]
                quantity_valid=isinstance(qty,int) and not isinstance(qty,bool) and qty>0
                price_valid=isinstance(price,int) and not isinstance(price,bool) and price>0
                gross_valid=isinstance(gross,int) and not isinstance(gross,bool) and gross>=0
                expected_gross=qty*price if quantity_valid and price_valid else None
                if not quantity_valid or not price_valid or not gross_valid or gross!=expected_gross:
                    findings.append(self._finding(client_id,row,"FILL-NOTIONAL","INVALID",str(expected_gross),str(gross),"Reconcile fill quantity and execution price; database quantity, price and notional must be positive integer paise and units."))
                payload=self._json_object(row["payload_json"])
                reference=payload.get("reference_notional_paise")
                if isinstance(reference,bool) or not isinstance(reference,int) or reference<=0 or not gross_valid or not isinstance(slip,int) or isinstance(slip,bool) or slip<0 or slip!=abs(gross-reference):
                    findings.append(self._finding(client_id,row,"FILL-SLIPPAGE","INVALID","abs(execution - reference notional)",f"{slip}; reference={reference}","Reconcile reference price, execution price and slippage calculation."))
                fees_valid=isinstance(fees,int) and not isinstance(fees,bool) and fees>=0
                expected_cash=-(gross+fees) if gross_valid and fees_valid and row["side"]=="BUY" else gross-fees if gross_valid and fees_valid and row["side"]=="SELL" else None
                if expected_cash is None or expected_cash!=row["cash_movement_paise"]:
                    findings.append(self._finding(client_id,row,"FILL-COST-ARITHMETIC","INVALID",str(expected_cash),f"cash={row['cash_movement_paise']}, fee={fees}","Reconcile order side, gross, fee and cash movement."))
                metadata = instruments.get(row["instrument_id"]) if instruments is not None else None
                metadata_problem = self._instrument_metadata_problem(row["instrument_id"], metadata)
                if metadata_problem:
                    findings.append(self._finding(client_id,row,"FILL-INSTRUMENT-METADATA","INCONCLUSIVE", "complete matching INR instrument metadata", metadata_problem, "Supply a validated instrument definition for the fill; audit cannot verify its identity or lot size."))
                elif quantity_valid and qty % metadata.lot_size:
                    findings.append(self._finding(client_id,row,"FILL-LOT-SIZE","INVALID",f"multiple of {metadata.lot_size}",str(qty),"Check submitted quantity against instrument lot size."))
                if quantity_valid and row["side"]=="BUY": positions[row["instrument_id"]]=positions.get(row["instrument_id"],0)+qty
                elif quantity_valid and row["side"]=="SELL": positions[row["instrument_id"]]=positions.get(row["instrument_id"],0)-qty
                if positions.get(row["instrument_id"],0)>self.maximum_position_quantity:
                    findings.append(self._finding(client_id,row,"POSITION-LIMIT","INVALID",str(self.maximum_position_quantity),str(positions[row["instrument_id"]]),"Check configured maximum quantity and position history."))
                if positions.get(row["instrument_id"],0)<0:
                    findings.append(self._finding(client_id,row,"NEGATIVE-HOLDING","INVALID","non-negative quantity",str(positions[row["instrument_id"]]),"Investigate short-sale controls and prior fill completeness."))
                if positions.get(row["instrument_id"])==0: positions.pop(row["instrument_id"])
                if isinstance(row["cash_movement_paise"],int) and not isinstance(row["cash_movement_paise"],bool):
                    cash+=row["cash_movement_paise"]
                if isinstance(row["resulting_version"],int) and not isinstance(row["resulting_version"],bool):
                    version=row["resulting_version"]
                if isinstance(row["trading_session"],int) and not isinstance(row["trading_session"],bool) and isinstance(reference,int) and not isinstance(reference,bool):
                    turnover_by_order[order]=(row["trading_session"],reference,row["event_id"])
            elif version is not None and row["resulting_version"]!=version:
                findings.append(self._finding(client_id,row,"NON-ECONOMIC-VERSION","INVALID",str(version),str(row["resulting_version"]),"Review event version that does not match the replayed portfolio state."))
            if row["event_type"] not in {"INITIAL_FUNDING","CASH_FLOW","FILL"} and row["resulting_version"]>(version if version is not None else row["resulting_version"]):
                findings.append(self._finding(client_id,row,"UNAUTHORIZED-VERSION","WARNING",str(version),str(row["resulting_version"]),"Review state-version changes that have no economic ledger event."))
            if kind in {"INITIAL_FUNDING","CASH_FLOW","FILL"}:
                last_update=datetime.fromisoformat(row["timestamp"])
        if account["ledger_seq"]!=len(rows):
            chain_ok=False
            findings.append(self._finding(client_id,None,"LEDGER-HEAD-SEQ","INVALID",str(len(rows)),str(account["ledger_seq"]),"Investigate missing events or account head mutation."))
        if account["ledger_head_hash"]!=previous:
            chain_ok=False
            findings.append(self._finding(client_id,None,"LEDGER-HEAD-HASH","INVALID",previous,account["ledger_head_hash"],"Investigate stored account head hash mismatch."))
        if not any(row["event_type"]=="INITIAL_FUNDING" for row in rows):
            findings.append(self._finding(client_id,None,"INITIAL-FUNDING-MISSING","INCONCLUSIVE","one initial funding event","missing","Obtain complete original account opening ledger."))
        if sum(row["event_type"]=="INITIAL_FUNDING" for row in rows)!=1:
            findings.append(self._finding(client_id,None,"INITIAL-FUNDING-DUPLICATE","INVALID","one initial funding event",str(sum(row["event_type"]=="INITIAL_FUNDING" for row in rows)),"Investigate duplicate account opening events."))
        if cash<0:
            findings.append(self._finding(client_id,None,"NEGATIVE-CASH","INVALID","cash >= 0",str(cash),"Investigate missing or inconsistent cash events."))
        persisted_positions=None
        holdings_blob=account["positions_json"]
        try:
            decoded=json.loads(holdings_blob)
            if not isinstance(decoded,dict) or any(not isinstance(iid,str) or not iid.strip() or isinstance(qty,bool) or not isinstance(qty,int) or qty<0 for iid,qty in decoded.items()):
                raise ValueError("positions must be an object of non-empty IDs to non-negative integer quantities")
            persisted_positions={iid:qty for iid,qty in decoded.items() if qty != 0}
        except (TypeError,ValueError,json.JSONDecodeError) as exc:
            findings.append(self._finding(client_id,None,"SNAPSHOT-POSITIONS-MALFORMED","INVALID","JSON object of non-negative integer quantities",f"{type(exc).__name__}: {exc}","Restore a valid snapshot from the authoritative ledger after investigation; auditor made no changes."))
        cash_ok=cash==account["cash_paise"]; holdings_ok=(positions==persisted_positions) if persisted_positions is not None else None; version_ok=version==account["version"]
        if not cash_ok: findings.append(self._finding(client_id,None,"CASH-RECONCILIATION","INVALID",str(cash),str(account["cash_paise"]),"Reconcile snapshot cash to ledger replay; do not auto-correct."))
        if holdings_ok is False: findings.append(self._finding(client_id,None,"HOLDINGS-RECONCILIATION","INVALID",str(positions),str(persisted_positions),"Reconcile snapshot holdings against complete fill history."))
        if not version_ok: findings.append(self._finding(client_id,None,"VERSION-RECONCILIATION","INVALID",str(version),str(account["version"]),"Investigate state version changes not explained by economic events."))
        latest_session=max((session for session,_,_ in turnover_by_order.values()),default=None)
        cutoff=None if latest_session is None else latest_session-self.turnover_window_sessions
        expected_turnover={(item["trading_session"],item["gross_notional_paise"],item["event_id"]) for item in turnover
            if latest_session is None or cutoff<item["trading_session"]<=latest_session}
        ledger_turnover={(session,notional,event_id) for session,notional,event_id in turnover_by_order.values()
            if latest_session is None or cutoff<session<=latest_session}
        if expected_turnover!=ledger_turnover:
            findings.append(self._finding(client_id,None,"TURNOVER-RECONCILIATION","INVALID",str(sorted(ledger_turnover)),str(sorted(expected_turnover)),"Reconcile turnover rows to fill event reference notionals."))
        if reservations:
            findings.append(self._finding(client_id,None,"ORPHAN-RESERVATION","INVALID","no completed synchronous reservation",str(len(reservations)),"Investigate pending proposal lifecycle; do not release without determining execution state."))
        order_set={row["order_id"] for row in orders}
        order_proposal={row["order_id"]:row["proposal_id"] for row in orders}
        proposal_by_id={row["proposal_id"]:row for row in proposals}
        for row in rows:
            if row["event_type"]=="FILL":
                if row["order_id"] not in order_set or order_proposal.get(row["order_id"])!=row["proposal_id"]:
                    findings.append(self._finding(client_id,row,"ORPHAN-FILL","INVALID","registered order ID and matching proposal",str(row["order_id"]),"Reconcile fill against proposal and order history."))
                proposal=proposal_by_id.get(row["proposal_id"])
                if proposal is None:
                    findings.append(self._finding(client_id,row,"FILL-PROPOSAL-MISSING","INVALID","recorded proposal result",str(row["proposal_id"]),"Recover proposal idempotency record and inspect execution lineage."))
                else:
                    result=self._json_object(proposal["result_json"])
                    if result.get("status") not in {"FILLED","PARTIAL"}:
                        findings.append(self._finding(client_id,row,"FILL-PROPOSAL-STATUS","INVALID","FILLED or PARTIAL proposal result",str(result.get("status")),"Reconcile fill event with saved proposal result."))
                    if result.get("filled_quantities",{}).get(row["order_id"])!=row["quantity"]:
                        findings.append(self._finding(client_id,row,"FILL-QUANTITY-RESULT","INVALID",str(row["quantity"]),str(result.get("filled_quantities",{}).get(row["order_id"])),"Reconcile committed fill quantity with stored execution result."))
                    costs=result.get("itemized_costs",{}).get(row["order_id"],{})
                    if costs and (costs.get("fees_paise")!=row["fees_paise"] or costs.get("slippage_paise")!=row["slippage_paise"] or costs.get("gross_notional_paise")!=row["gross_notional_paise"]):
                        findings.append(self._finding(client_id,row,"FILL-COST-RESULT","INVALID",str(costs),"ledger cost fields differ","Reconcile itemized result costs with ledger fields."))
        status="INVALID" if any(item.severity=="INVALID" for item in findings) else "INCONCLUSIVE" if any(item.severity=="INCONCLUSIVE" for item in findings) else "VALID"
        fill_history=tuple({"event_id":row["event_id"],"order_id":row["order_id"],"instrument_id":row["instrument_id"],"side":row["side"],"quantity":row["quantity"],"execution_price_paise":row["execution_price_paise"],"gross_notional_paise":row["gross_notional_paise"],"fees_paise":row["fees_paise"],"slippage_paise":row["slippage_paise"],"cash_movement_paise":row["cash_movement_paise"]} for row in rows if row["event_type"]=="FILL")
        turnover_report=tuple({"event_id":row["event_id"],"order_id":row["order_id"],"trading_session":row["trading_session"],"gross_notional_paise":row["gross_notional_paise"]} for row in turnover)
        return AuditReport(str(uuid4()),client_id,now,len(rows),rows[0]["event_id"] if rows else None,rows[-1]["event_id"] if rows else None,chain_ok,cash,positions,version,account["cash_paise"],persisted_positions,account["version"],cash_ok,holdings_ok,version_ok,tuple(findings),status,fill_history,turnover_report,sum(row["gross_notional_paise"] for row in turnover))

    def audit_all(self, *, instruments=None, audit_timestamp=None):
        try:
            connection=self._readonly_connection()
            connection.row_factory=sqlite3.Row
            connection.execute("BEGIN")
        except sqlite3.Error as exc:
            return (self._inconclusive("*", audit_timestamp or datetime.now(timezone.utc),f"cannot open audit database read-only: {exc}"),)
        try: clients=[row[0] for row in connection.execute("SELECT client_id FROM accounts ORDER BY client_id")]
        finally: connection.close()
        return tuple(self.audit_client(client,instruments=instruments,audit_timestamp=audit_timestamp) for client in clients)

    def _readonly_connection(self):
        uri=Path(self.database_path).resolve().as_uri()+"?mode=ro"
        connection=sqlite3.connect(uri,uri=True,timeout=10)
        connection.execute("PRAGMA query_only=ON")
        if connection.execute("PRAGMA query_only").fetchone()[0] != 1:
            connection.close()
            raise sqlite3.OperationalError("SQLite query_only could not be enabled")
        return connection

    @staticmethod
    def _instrument_metadata_problem(instrument_id, metadata):
        if metadata is None:
            return f"instrument definition missing for {instrument_id}"
        try:
            fields={name:getattr(metadata,name) for name in ("instrument_id","currency","asset_class","lot_size")}
        except (AttributeError,TypeError):
            return f"incomplete instrument definition for {instrument_id}"
        if fields["instrument_id"] != instrument_id:
            return f"instrument ID mismatch: expected {instrument_id}, got {fields['instrument_id']}"
        if not isinstance(fields["currency"],str) or fields["currency"] != "INR":
            return f"invalid fill currency metadata for {instrument_id}: {fields['currency']}"
        if not isinstance(fields["asset_class"],str) or not fields["asset_class"].strip():
            return f"missing instrument category for {instrument_id}"
        if isinstance(fields["lot_size"],bool) or not isinstance(fields["lot_size"],int) or fields["lot_size"]<=0:
            return f"invalid lot size metadata for {instrument_id}: {fields['lot_size']}"
        return None

    @staticmethod
    def _json_object(raw):
        try:
            value=json.loads(raw)
        except (TypeError,ValueError,json.JSONDecodeError):
            return {}
        return value if isinstance(value,dict) else {}

    def _finding(self,client,row,code,severity,expected,actual,recommendation):
        material=f"{client}|{code}|{row['event_id'] if row else ''}|{actual}"
        return AuditFinding(hashlib.sha256(material.encode()).hexdigest()[:24],severity,client,row["event_id"] if row else None,row["order_id"] if row else None,expected,actual,code.replace("-"," ").lower(),recommendation)

    def _inconclusive(self,client,now,explanation):
        finding=AuditFinding(hashlib.sha256(f"{client}|{explanation}".encode()).hexdigest()[:24],"INCONCLUSIVE",client,None,None,"complete ledger and snapshot", "unavailable",explanation,"Restore or locate required audit data; no repair was attempted.")
        return AuditReport(str(uuid4()),client,now,0,None,None,None,None,None,None,None,None,None,None,None,None,(finding,),"INCONCLUSIVE")
