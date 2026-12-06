"""Serialized execution authority integrating compliance, broker, state and ledger."""

from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import threading
from typing import Callable, Mapping, Sequence

from atlas.compliance.engine import ComplianceDecision, ComplianceEngine
from atlas.compliance.engine import ProjectedPortfolio, RuleResult
from atlas.compliance.rules import TurnoverEvent
from atlas.execution.broker import BrokerSimulator, BrokerOrderResult, TentativeFill
from atlas.execution.repository import StateRepository, canonical_json
from atlas.market_data.models import MarketObservation
from atlas.models import ClientMandate, ExecutionResult, Instrument, PortfolioSnapshot, Proposal


class ExecutionService:
    """The only service permitted to initialize or mutate authoritative portfolio state."""

    def __init__(self, repository: StateRepository, compliance: ComplianceEngine,
                 broker: BrokerSimulator, *, failure_injector: Callable[[str], None] | None = None):
        self.repository = repository
        self.compliance = compliance
        self.broker = broker
        self.failure_injector = failure_injector or (lambda _stage: None)
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    def _lock_for(self, client_id: str) -> threading.RLock:
        with self._locks_guard:
            return self._locks.setdefault(client_id, threading.RLock())

    def open_account(self, mandate: ClientMandate, *, timestamp: datetime) -> PortfolioSnapshot:
        self._require_aware(timestamp)
        with self._lock_for(mandate.client_id):
            with self.repository.transaction() as connection:
                if self.repository.account_exists(connection, mandate.client_id):
                    raise ValueError(f"account already exists for {mandate.client_id}")
                self.repository.initialize_account(connection, mandate.client_id, mandate.initial_investment_paise, timestamp)
            return self.repository.load_snapshot(mandate.client_id)

    def current_snapshot(self, client_id: str) -> PortfolioSnapshot:
        return self.repository.load_snapshot(client_id)

    def execute(self, mandate: ClientMandate, proposal: Proposal,
                instruments: Mapping[str, Instrument] | Sequence[Instrument],
                observations: Sequence[MarketObservation], *, trading_session: int,
                execution_timestamp: datetime | None = None) -> ExecutionResult:
        timestamp = execution_timestamp or proposal.decision_timestamp
        self._require_aware(timestamp)
        instrument_map = dict(instruments) if isinstance(instruments, Mapping) else {item.instrument_id: item for item in instruments}
        proposal_id = self._proposal_id(proposal)
        order_ids = self._order_ids(proposal, proposal_id)
        request_hash = self._request_hash(proposal)
        with self._lock_for(proposal.client_id):
            try:
                with self.repository.transaction() as connection:
                    account = self.repository.account_row(connection, proposal.client_id)
                    if account is None:
                        raise KeyError(f"unknown client account: {proposal.client_id}")
                    prior = connection.execute("SELECT request_hash,result_json FROM proposal_records WHERE proposal_id=?", (proposal_id,)).fetchone()
                    if prior:
                        if prior["request_hash"] != request_hash:
                            return self._conflict_result(mandate, proposal, proposal_id, timestamp, account["version"], connection)
                        previous = self._result_from_json(prior["result_json"])
                        return ExecutionResult(**{**asdict(previous), "replayed_idempotently": True})
                    if len(set(order_ids.values())) != len(order_ids):
                        result = self._reject(connection, mandate, proposal, proposal_id, request_hash, timestamp,
                            account["version"], "ORDER-ID-01: order identifiers must be unique within a proposal",
                            turnover_before=0, order_ids=order_ids)
                        return result
                    duplicate_order = connection.execute("SELECT order_id FROM order_records WHERE client_id=? AND order_id IN (%s) LIMIT 1" % ",".join("?" for _ in order_ids),
                        (proposal.client_id, *order_ids.values())).fetchone() if order_ids else None
                    if duplicate_order:
                        result = self._reject(connection, mandate, proposal, proposal_id, request_hash, timestamp,
                            self.repository.account_row(connection, proposal.client_id)["version"],
                            f"ORDER-ID-02: order identifier {duplicate_order['order_id']} was already used",
                            turnover_before=0, order_ids=order_ids)
                        return result
                    for order_id in order_ids.values():
                        connection.execute("INSERT INTO order_records(client_id,order_id,proposal_id) VALUES(?,?,?)",
                            (proposal.client_id, order_id, proposal_id))
                    snapshot = self.repository.snapshot_from_row(account)
                    self._expire_turnover(connection, proposal.client_id, trading_session, timestamp, snapshot.version)
                    turnover_before = self._rolling_turnover(connection, proposal.client_id, trading_session)
                    turnover_events = self._rolling_events(connection, proposal.client_id, trading_session)
                    compliance_decision = self.compliance.evaluate(mandate, snapshot, proposal, instrument_map,
                        observations, trading_session=trading_session, turnover_history=turnover_events)
                    if not compliance_decision.allowed:
                        result = self._reject(connection, mandate, proposal, proposal_id, request_hash, timestamp,
                            snapshot.version, *compliance_decision.rejection_reasons, turnover_before=turnover_before,
                            order_ids=order_ids, decision=compliance_decision)
                        return result
                    prices = {row.instrument_id: row.value for row in observations
                              if row.instrument_id in instrument_map and isinstance(row.value, int)}
                    reserved_notional = sum(order.quantity * prices[order.instrument_id] for order in proposal.orders)
                    connection.execute("INSERT INTO turnover_reservations VALUES(?,?,?,?,?)",
                        (proposal_id, proposal.client_id, trading_session, reserved_notional, timestamp.isoformat()))
                    reservation_event = self.repository.append_event(connection, client_id=proposal.client_id,
                        event_type="TURNOVER_RESERVED", timestamp=timestamp, trading_session=trading_session,
                        proposal_id=proposal_id, resulting_version=snapshot.version,
                        gross_notional_paise=reserved_notional, payload={"reserved_gross_notional_paise": reserved_notional})
                    self.failure_injector("after_reservation")
                    broker_results = self.broker.simulate(proposal, prices, order_ids)
                    fills = tuple(item.fill for item in broker_results if item.fill is not None)
                    if not fills:
                        event_ids = [reservation_event]
                        self._record_residuals(connection, proposal, proposal_id, timestamp, trading_session,
                                               snapshot.version, broker_results, event_ids)
                        released_event = self._release_reservation(connection, proposal_id, proposal.client_id,
                            timestamp, trading_session, snapshot.version, reserved_notional, 0)
                        event_ids.append(released_event)
                        reasons = tuple(item.reason for item in broker_results if item.reason)
                        broker_rejected_event = self.repository.append_event(connection, client_id=proposal.client_id,
                            event_type="BROKER_REJECTED", timestamp=timestamp, trading_session=trading_session,
                            proposal_id=proposal_id, resulting_version=snapshot.version,
                            payload={"reasons": list(reasons)})
                        event_ids.append(broker_rejected_event)
                        result = self._make_result("REJECTED", mandate, proposal, proposal_id, snapshot.version,
                            snapshot.version, broker_results, (), turnover_before, turnover_before,
                            timestamp, tuple(event_ids), reasons or ("broker produced no fills",),
                            (compliance_decision,))
                        self._save_result(connection, proposal_id, proposal.client_id, request_hash, result, timestamp)
                        return result

                    tentative = self._apply_fills(snapshot, fills, timestamp)
                    actual_turnover = tuple(TurnoverEvent(trading_session, fill.reference_notional_paise) for fill in fills)
                    post = self.compliance.validate_post_trade(mandate, tentative, instrument_map, observations,
                        as_of=timestamp, trading_session=trading_session,
                        turnover_history=turnover_events + actual_turnover)
                    if not post.allowed:
                        event_ids = [reservation_event]
                        self._record_residuals(connection, proposal, proposal_id, timestamp, trading_session,
                                               snapshot.version, broker_results, event_ids)
                        released_event = self._release_reservation(connection, proposal_id, proposal.client_id,
                            timestamp, trading_session, snapshot.version, reserved_notional,
                            sum(fill.reference_notional_paise for fill in fills))
                        reasons = post.rejection_reasons
                        event_ids.append(released_event)
                        failure_event = self.repository.append_event(connection, client_id=proposal.client_id, event_type="POST_TRADE_REJECTED",
                            timestamp=timestamp, trading_session=trading_session, proposal_id=proposal_id,
                            resulting_version=snapshot.version, payload={"reasons": list(reasons), "tentative_fill_count": len(fills)})
                        rejected_results = tuple(BrokerOrderResult(item.order_id, item.instrument_id, item.requested_quantity,
                            0, item.requested_quantity, "REJECTED", "CANCELLED", "actual post-trade compliance rejected all tentative fills", None)
                            for item in broker_results)
                        result = self._make_result("REJECTED", mandate, proposal, proposal_id, snapshot.version,
                            snapshot.version, rejected_results, (), turnover_before, turnover_before, timestamp,
                            tuple(event_ids + [failure_event]), reasons, (compliance_decision, post))
                        self._save_result(connection, proposal_id, proposal.client_id, request_hash, result, timestamp)
                        return result

                    self.repository.update_account(connection, tentative, expected_version=snapshot.version)
                    self.failure_injector("after_state_update")
                    event_ids = [reservation_event]
                    for fill in fills:
                        event_id = self.repository.append_event(connection, client_id=proposal.client_id, event_type="FILL",
                            timestamp=timestamp, trading_session=trading_session, proposal_id=proposal_id,
                            order_id=fill.order_id, instrument_id=fill.instrument_id, side=fill.side,
                            quantity=fill.quantity, execution_price_paise=fill.execution_price_paise,
                            gross_notional_paise=fill.gross_notional_paise, fees_paise=fill.fee_paise,
                            slippage_paise=fill.slippage_paise, cash_movement_paise=fill.cash_movement_paise,
                            resulting_version=tentative.version, payload={"reference_price_paise": fill.reference_price_paise,
                                "reference_notional_paise": fill.reference_notional_paise})
                        event_ids.append(event_id)
                        self.repository.insert_turnover(connection, event_id=event_id, client_id=proposal.client_id,
                            proposal_id=proposal_id, order_id=fill.order_id, trading_session=trading_session,
                            gross_notional_paise=fill.reference_notional_paise)
                    self.failure_injector("after_fill_ledger")
                    self._record_residuals(connection, proposal, proposal_id, timestamp, trading_session,
                                           tentative.version, broker_results, event_ids)
                    filled_notional = sum(fill.reference_notional_paise for fill in fills)
                    released_event = self._release_reservation(connection, proposal_id, proposal.client_id,
                        timestamp, trading_session, tentative.version, reserved_notional, filled_notional)
                    event_ids.append(released_event)
                    status = "FILLED" if all(item.filled_quantity == item.requested_quantity for item in broker_results) else "PARTIAL"
                    turnover_after = turnover_before + filled_notional
                    result = self._make_result(status, mandate, proposal, proposal_id, snapshot.version,
                        tentative.version, broker_results, fills, turnover_before, turnover_after,
                        timestamp, tuple(event_ids), (), (compliance_decision, post))
                    self._save_result(connection, proposal_id, proposal.client_id, request_hash, result, timestamp)
                    self.failure_injector("before_commit")
                    return result
            except Exception as exc:
                return self._record_failure(mandate, proposal, proposal_id, request_hash, timestamp,
                                            trading_session, order_ids, str(exc))

    def apply_cash_flow(self, mandate: ClientMandate, amount_paise: int, *, timestamp: datetime,
                        trading_session: int | None = None) -> PortfolioSnapshot:
        if isinstance(amount_paise, bool) or not isinstance(amount_paise, int):
            raise TypeError("cash flow must be integer paise")
        self._require_aware(timestamp)
        with self._lock_for(mandate.client_id):
            with self.repository.transaction() as connection:
                account = self.repository.account_row(connection, mandate.client_id)
                if account is None:
                    raise KeyError(f"unknown client account: {mandate.client_id}")
                snapshot = self.repository.snapshot_from_row(account)
                if snapshot.cash_paise + amount_paise < 0:
                    raise ValueError("cash flow would make cash negative")
                updated = PortfolioSnapshot(snapshot.client_id, snapshot.version + 1,
                    snapshot.cash_paise + amount_paise, snapshot.positions, timestamp)
                self.repository.update_account(connection, updated, expected_version=snapshot.version)
                self.repository.append_event(connection, client_id=mandate.client_id, event_type="CASH_FLOW",
                    timestamp=timestamp, trading_session=trading_session, cash_movement_paise=amount_paise,
                    resulting_version=updated.version, payload={"amount_paise": amount_paise})
            return self.repository.load_snapshot(mandate.client_id)

    def _rolling_events(self, connection, client_id, session):
        window = self.compliance.rules.turnover_window_trading_sessions
        return (self.repository.executed_turnover(connection, client_id, session, window)
                + self.repository.reservations(connection, client_id, session, window))

    def _expire_turnover(self, connection, client_id, session, timestamp, version):
        cutoff = session - self.compliance.rules.turnover_window_trading_sessions
        expired = connection.execute("SELECT proposal_id,gross_notional_paise FROM turnover_reservations WHERE client_id=? AND trading_session<=?",
                                     (client_id, cutoff)).fetchall()
        for row in expired:
            self.repository.append_event(connection, client_id=client_id, event_type="TURNOVER_RESERVATION_EXPIRED",
                timestamp=timestamp, trading_session=session, proposal_id=row["proposal_id"],
                resulting_version=version, gross_notional_paise=row["gross_notional_paise"],
                payload={"expired_after_window": self.compliance.rules.turnover_window_trading_sessions})
        connection.execute("DELETE FROM turnover_reservations WHERE client_id=? AND trading_session<=?", (client_id, cutoff))
        connection.execute("DELETE FROM turnover_events WHERE client_id=? AND trading_session<=?", (client_id, cutoff))

    def _rolling_turnover(self, connection, client_id, session):
        return sum(item.gross_notional_paise for item in self._rolling_events(connection, client_id, session))

    def _apply_fills(self, snapshot, fills: Sequence[TentativeFill], timestamp):
        cash = snapshot.cash_paise
        positions = dict(snapshot.positions)
        for fill in fills:
            cash += fill.cash_movement_paise
            delta = fill.quantity if fill.side == "BUY" else -fill.quantity
            positions[fill.instrument_id] = positions.get(fill.instrument_id, 0) + delta
            if positions[fill.instrument_id] < 0:
                raise ValueError(f"tentative broker result creates short position in {fill.instrument_id}")
            if positions[fill.instrument_id] == 0:
                positions.pop(fill.instrument_id)
        if cash < 0:
            raise ValueError("tentative broker result creates negative cash")
        return PortfolioSnapshot(snapshot.client_id, snapshot.version + 1, cash, positions, timestamp)

    def _record_residuals(self, connection, proposal, proposal_id, timestamp, session, version, results, event_ids=None):
        for item in results:
            if item.unfilled_quantity <= 0:
                continue
            event_id = self.repository.append_event(connection, client_id=proposal.client_id,
                event_type="RESIDUAL_CANCELLED", timestamp=timestamp, trading_session=session,
                proposal_id=proposal_id, order_id=item.order_id, instrument_id=item.instrument_id,
                side=next(order.side for order in proposal.orders if order.instrument_id == item.instrument_id),
                quantity=item.unfilled_quantity, resulting_version=version,
                payload={"residual_status": item.residual_status, "reason": item.reason})
            if event_ids is not None:
                event_ids.append(event_id)

    def _release_reservation(self, connection, proposal_id, client_id, timestamp, session,
                             version, reserved, filled):
        connection.execute("DELETE FROM turnover_reservations WHERE proposal_id=?", (proposal_id,))
        unused = max(0, reserved - filled)
        return self.repository.append_event(connection, client_id=client_id, event_type="TURNOVER_RESERVATION_RELEASED",
            timestamp=timestamp, trading_session=session, proposal_id=proposal_id, resulting_version=version,
            gross_notional_paise=unused, payload={"reserved_paise": reserved, "filled_reference_notional_paise": filled,
                "released_unused_paise": unused})

    def _reject(self, connection, mandate, proposal, proposal_id, request_hash, timestamp, version,
                *reasons, turnover_before=0, order_ids=None, decision=None, event_type="PROPOSAL_REJECTED"):
        why = tuple(reasons)
        event_id = self.repository.append_event(connection, client_id=proposal.client_id, event_type=event_type,
            timestamp=timestamp, trading_session=None, proposal_id=proposal_id, resulting_version=version,
            payload={"reasons": list(why)})
        results = tuple(BrokerOrderResult((order.order_id or f"{proposal_id}:order:{index+1}"), order.instrument_id,
            order.quantity, 0, order.quantity, "REJECTED", "CANCELLED", "not submitted", None)
            for index, order in enumerate(proposal.orders))
        result = self._make_result("REJECTED", mandate, proposal, proposal_id, proposal.expected_snapshot_version,
            version, results, (), turnover_before, turnover_before, timestamp, (event_id,), why,
            (decision,) if decision is not None else ())
        self._save_result(connection, proposal_id, proposal.client_id, request_hash, result, timestamp)
        return result

    def _conflict_result(self, mandate, proposal, proposal_id, timestamp, version, connection):
        reason = "IDEMPOTENCY-01: proposal_id was already used for a different request payload"
        event_id = self.repository.append_event(connection, client_id=proposal.client_id, event_type="IDEMPOTENCY_CONFLICT",
            timestamp=timestamp, proposal_id=proposal_id, resulting_version=version, payload={"reason": reason})
        return ExecutionResult("REJECTED", {}, 0, 0, version, (event_id,), (reason,), mandate.client_id,
            proposal_id, proposal.expected_snapshot_version, execution_timestamp=timestamp)

    def _record_failure(self, mandate, proposal, proposal_id, request_hash, timestamp, session, order_ids, error):
        reasons = (f"EXECUTION-FAILURE: atomic execution rolled back: {error}",)
        try:
            with self.repository.transaction() as connection:
                account = self.repository.account_row(connection, proposal.client_id)
                if account is None:
                    return ExecutionResult("FAILED", {}, 0, 0, None, reasons=reasons, client_id=proposal.client_id,
                        proposal_id=proposal_id, original_snapshot_version=proposal.expected_snapshot_version,
                        execution_timestamp=timestamp)
                event_id = self.repository.append_event(connection, client_id=proposal.client_id,
                    event_type="EXECUTION_FAILURE", timestamp=timestamp, trading_session=session,
                    proposal_id=proposal_id, resulting_version=account["version"], payload={"error": error})
                statuses = {order_ids[i]: "FAILED" for i in range(len(proposal.orders))}
                result = ExecutionResult("FAILED", {}, 0, 0, account["version"], (event_id,), reasons,
                    mandate.client_id, proposal_id, proposal.expected_snapshot_version,
                    order_statuses=statuses, unfilled_quantities={order_ids[i]: order.quantity for i, order in enumerate(proposal.orders)},
                    turnover_before_paise=0, turnover_after_paise=0, execution_timestamp=timestamp)
                prior = connection.execute("SELECT 1 FROM proposal_records WHERE proposal_id=?", (proposal_id,)).fetchone()
                if not prior:
                    self._save_result(connection, proposal_id, proposal.client_id, request_hash, result, timestamp)
                return result
        except Exception:
            return ExecutionResult("FAILED", {}, 0, 0, None, reasons=reasons, client_id=mandate.client_id,
                proposal_id=proposal_id, original_snapshot_version=proposal.expected_snapshot_version,
                execution_timestamp=timestamp)

    def _make_result(self, status, mandate, proposal, proposal_id, original_version, resulting_version,
                     broker_results, fills, turnover_before, turnover_after,
                     timestamp, event_ids, reasons, decisions):
        filled = {fill.order_id: fill.quantity for fill in fills}
        unfilled = {item.order_id: item.unfilled_quantity for item in broker_results if item.unfilled_quantity}
        statuses = {item.order_id: item.status for item in broker_results}
        avg = {fill.order_id: fill.execution_price_paise for fill in fills}
        costs = {fill.order_id: {"fees_paise": fill.fee_paise, "slippage_paise": fill.slippage_paise,
                  "gross_notional_paise": fill.gross_notional_paise,
                  "reference_notional_paise": fill.reference_notional_paise} for fill in fills}
        return ExecutionResult(status, filled, sum(x.fee_paise for x in fills), sum(x.slippage_paise for x in fills),
            resulting_version, tuple(event_ids), tuple(reasons), mandate.client_id, proposal_id, original_version,
            statuses, unfilled, avg, costs, tuple(decisions), turnover_before, turnover_after, timestamp)

    def _save_result(self, connection, proposal_id, client_id, request_hash, result, timestamp):
        connection.execute("INSERT INTO proposal_records VALUES(?,?,?,?,?,?)",
            (proposal_id, client_id, request_hash, result.status, self._result_json(result), timestamp.isoformat()))

    @staticmethod
    def _proposal_id(proposal):
        if proposal.proposal_id:
            return proposal.proposal_id
        digest = hashlib.sha256(ExecutionService._request_payload(proposal).encode("utf-8")).hexdigest()
        return f"atlas-{digest[:32]}"

    @staticmethod
    def _order_ids(proposal, proposal_id):
        result = {}
        for index, order in enumerate(proposal.orders):
            result[index] = order.order_id or f"{proposal_id}:order:{index+1}"
        return result

    @staticmethod
    def _request_payload(proposal):
        return canonical_json({"client_id": proposal.client_id, "version": proposal.expected_snapshot_version,
            "decision_timestamp": proposal.decision_timestamp.isoformat(), "agent": proposal.agent,
            "rationale": proposal.rationale, "orders": [{"instrument_id": o.instrument_id, "side": o.side,
                "quantity": o.quantity, "order_type": o.order_type, "order_id": o.order_id} for o in proposal.orders]})

    @staticmethod
    def _request_hash(proposal):
        return hashlib.sha256(ExecutionService._request_payload(proposal).encode("utf-8")).hexdigest()

    @staticmethod
    def _result_json(result):
        decisions = []
        for decision in result.compliance_decisions:
            if decision is None:
                continue
            projected = decision.projected_portfolio
            decisions.append({"allowed": decision.allowed, "client_id": decision.client_id,
                "evaluated_snapshot_version": decision.evaluated_snapshot_version, "ruleset_version": decision.ruleset_version,
                "decision_timestamp": decision.decision_timestamp.isoformat(),
                "projected_portfolio": None if projected is None else {"client_id": projected.client_id,
                    "cash_paise": projected.cash_paise, "positions": dict(projected.positions),
                    "marked_value_paise": projected.marked_value_paise, "transaction_cost_paise": projected.transaction_cost_paise,
                    "slippage_paise": projected.slippage_paise, "gross_turnover_paise": projected.gross_turnover_paise},
                "rule_results": [{"rule_id": x.rule_id, "passed": x.passed, "severity_before": str(x.severity_before),
                    "severity_after": str(x.severity_after), "explanation": x.explanation, "remediated": x.remediated} for x in decision.rule_results],
                "rejection_reasons": list(decision.rejection_reasons)})
        payload = {"status": result.status, "filled_quantities": result.filled_quantities,
            "transaction_cost_paise": result.transaction_cost_paise, "slippage_paise": result.slippage_paise,
            "resulting_snapshot_version": result.resulting_snapshot_version, "ledger_event_ids": result.ledger_event_ids,
            "reasons": result.reasons, "client_id": result.client_id, "proposal_id": result.proposal_id,
            "original_snapshot_version": result.original_snapshot_version, "order_statuses": result.order_statuses,
            "unfilled_quantities": result.unfilled_quantities, "average_execution_prices_paise": result.average_execution_prices_paise,
            "itemized_costs": result.itemized_costs, "compliance_decisions": decisions,
            "turnover_before_paise": result.turnover_before_paise, "turnover_after_paise": result.turnover_after_paise,
            "execution_timestamp": result.execution_timestamp.isoformat() if result.execution_timestamp else None}
        return canonical_json(payload)

    @staticmethod
    def _result_from_json(text):
        data = json.loads(text)
        decisions = []
        for item in data.get("compliance_decisions", []):
            projected_data = item["projected_portfolio"]
            projected = None if projected_data is None else ProjectedPortfolio(
                projected_data["client_id"], projected_data["cash_paise"], projected_data["positions"],
                projected_data["marked_value_paise"], projected_data["transaction_cost_paise"],
                projected_data["slippage_paise"], projected_data["gross_turnover_paise"])
            results = tuple(RuleResult(row["rule_id"], row["passed"], Decimal(row["severity_before"]),
                Decimal(row["severity_after"]), row["explanation"], row["remediated"])
                for row in item["rule_results"])
            decisions.append(ComplianceDecision(item["allowed"], item["client_id"],
                item["evaluated_snapshot_version"], item["ruleset_version"],
                datetime.fromisoformat(item["decision_timestamp"]), projected, results,
                tuple(item["rejection_reasons"])))
        return ExecutionResult(data["status"], data["filled_quantities"], data["transaction_cost_paise"],
            data["slippage_paise"], data["resulting_snapshot_version"], tuple(data["ledger_event_ids"]),
            tuple(data["reasons"]), data["client_id"], data["proposal_id"], data["original_snapshot_version"],
            data["order_statuses"], data["unfilled_quantities"], data["average_execution_prices_paise"],
            data["itemized_costs"], tuple(decisions), data["turnover_before_paise"], data["turnover_after_paise"],
            datetime.fromisoformat(data["execution_timestamp"]) if data["execution_timestamp"] else None)

    @staticmethod
    def _with_event_ids(result, event_ids):
        return ExecutionResult(**{**asdict(result), "ledger_event_ids": tuple(event_ids)})

    @staticmethod
    def _require_aware(moment):
        if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
