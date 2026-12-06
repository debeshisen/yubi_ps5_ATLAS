"""Pure compliance authority for proposal validation and state projections."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Mapping, Sequence

from atlas.market_data.models import MarketObservation, QualityFlag
from atlas.models import ClientMandate, Instrument, Order, PortfolioSnapshot, Proposal
from atlas.money import apply_ratio
from atlas.compliance.rules import ComplianceRules, TurnoverEvent


@dataclass(frozen=True)
class ProjectedPortfolio:
    client_id: str
    cash_paise: int
    positions: Mapping[str, int]
    marked_value_paise: int
    transaction_cost_paise: int
    slippage_paise: int
    gross_turnover_paise: int


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    passed: bool
    severity_before: Decimal
    severity_after: Decimal
    explanation: str
    remediated: bool = False


@dataclass(frozen=True)
class ComplianceDecision:
    allowed: bool
    client_id: str
    evaluated_snapshot_version: int
    ruleset_version: str
    decision_timestamp: datetime
    projected_portfolio: ProjectedPortfolio | None
    rule_results: tuple[RuleResult, ...]
    rejection_reasons: tuple[str, ...]

    @property
    def reasons(self) -> tuple[str, ...]:
        return self.rejection_reasons


class ComplianceEngine:
    """Deterministic rules-only service. It never mutates snapshots or executes orders."""

    def __init__(self, rules: ComplianceRules):
        self.rules = rules

    def evaluate(self, mandate: ClientMandate, portfolio: PortfolioSnapshot, proposal: Proposal,
                 instruments: Mapping[str, Instrument] | Sequence[Instrument],
                 observations: Sequence[MarketObservation], *, trading_session: int,
                 turnover_history: Sequence[TurnoverEvent] = ()) -> ComplianceDecision:
        instrument_map = dict(instruments) if isinstance(instruments, Mapping) else {item.instrument_id: item for item in instruments}
        reasons: list[str] = []
        results: list[RuleResult] = []
        timestamp = proposal.decision_timestamp
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            reasons.append("SNAPSHOT-03: decision timestamp must be timezone-aware")
        if proposal.client_id != mandate.client_id or portfolio.client_id != mandate.client_id:
            reasons.append("SNAPSHOT-01: mandate, proposal and portfolio client IDs must match")
        if proposal.expected_snapshot_version != portfolio.version:
            reasons.append(f"SNAPSHOT-02: proposal expects version {proposal.expected_snapshot_version}, evaluated snapshot is {portfolio.version}")
        if portfolio.valuation_timestamp > timestamp:
            reasons.append("SNAPSHOT-04: portfolio valuation timestamp is after decision timestamp")
        if isinstance(trading_session, bool) or not isinstance(trading_session, int) or trading_session < 0:
            reasons.append("TURNOVER-01: trading_session must be a non-negative integer")
        if not proposal.orders:
            reasons.append("ORDER-01: proposal batch must contain at least one order")
        if len({order.instrument_id for order in proposal.orders}) != len(proposal.orders):
            reasons.append("ORDER-02: duplicate instrument orders are not allowed; consolidate to one order per instrument")
        prices: dict[str, int] = {}
        observation_by_id: dict[str, MarketObservation] = {}
        seen_observation_ids: set[str] = set()
        for row in observations:
            if row.instrument_id not in instrument_map:
                reasons.append(f"DATA-01: unknown instrument in market observations: {row.instrument_id}")
                continue
            if row.instrument_id in seen_observation_ids:
                reasons.append(f"DATA-02: duplicate price observations for {row.instrument_id}")
                continue
            seen_observation_ids.add(row.instrument_id)
            if row.observed_at > timestamp:
                reasons.append(f"DATA-03: future observation for {row.instrument_id}")
                continue
            if row.available_at is None:
                if self.rules.require_availability_timestamp:
                    reasons.append(f"DATA-04: missing availability timestamp for {row.instrument_id}")
                    continue
            elif row.available_at > timestamp:
                reasons.append(f"DATA-05: price for {row.instrument_id} was not available by decision time")
                continue
            age = timestamp - row.observed_at
            if age.total_seconds() < 0 or age.total_seconds() > self.rules.max_price_age_seconds or QualityFlag.STALE in row.quality_flags:
                reasons.append(f"DATA-06: stale price for {row.instrument_id}; age {age}")
                continue
            if QualityFlag.INVALID in row.quality_flags or QualityFlag.MISSING in row.quality_flags:
                reasons.append(f"DATA-07: invalid or missing price for {row.instrument_id}")
                continue
            if row.currency != "INR" or row.unit != "paise_per_unit" or isinstance(row.value, bool) or not isinstance(row.value, int) or row.value <= 0:
                reasons.append(f"DATA-08: invalid price unit/value for {row.instrument_id}; expected positive integer INR paise per unit")
                continue
            observation_by_id[row.instrument_id] = row
            prices[row.instrument_id] = row.value

        for order in proposal.orders:
            instrument = instrument_map.get(order.instrument_id)
            if instrument is None:
                reasons.append(f"INSTRUMENT-01: unknown instrument {order.instrument_id}")
                continue
            if not isinstance(order.quantity, int) or isinstance(order.quantity, bool) or order.quantity <= 0:
                reasons.append(f"ORDER-03: {order.instrument_id} quantity must be a positive integer")
                continue
            if order.side not in ("BUY", "SELL"):
                reasons.append(f"ORDER-04: invalid order side for {order.instrument_id}")
                continue
            if order.quantity % instrument.lot_size:
                reasons.append(f"ORDER-05: {order.instrument_id} quantity {order.quantity} is not a multiple of lot size {instrument.lot_size}")
            if order.side == "BUY" and order.instrument_id in mandate.restricted_instruments:
                reasons.append(f"MANDATE-01: {order.instrument_id} is restricted by the client mandate")
            if order.side == "BUY" and mandate.permitted_instruments and order.instrument_id not in mandate.permitted_instruments:
                reasons.append(f"MANDATE-02: {order.instrument_id} is not in the client's permitted instrument set")
            if instrument.liquidity_class not in self.rules.permitted_liquidity_classes:
                reasons.append(f"LIQUIDITY-01: {order.instrument_id} liquidity class {instrument.liquidity_class} is not permitted")
            if order.instrument_id not in prices:
                reasons.append(f"DATA-09: no valid fresh point-in-time price for {order.instrument_id}")
            if order.side == "SELL" and not self.rules.allow_short_selling and order.quantity > portfolio.positions.get(order.instrument_id, 0):
                reasons.append(f"SHORT-01: sell quantity for {order.instrument_id} exceeds held quantity")
        if reasons:
            return self._decision(False, mandate, portfolio, timestamp, None, results, reasons)
        missing_held_prices = set(portfolio.positions) - prices.keys()
        if missing_held_prices:
            return self._decision(False, mandate, portfolio, timestamp, None, results,
                [f"DATA-10: no fresh point-in-time price for existing holding {iid}" for iid in sorted(missing_held_prices)])

        # Consolidated projected state is built locally; the input snapshot is untouched.
        positions = dict(portfolio.positions)
        cash = portfolio.cash_paise
        total_cost = total_slippage = gross = 0
        for order in proposal.orders:
            price = prices[order.instrument_id]
            notional = order.quantity * price
            fee = max(apply_ratio(notional, self.rules.cost_model.transaction_cost_bps / Decimal(10000)), self.rules.cost_model.minimum_cost_paise)
            slip = apply_ratio(notional, self.rules.cost_model.slippage_bps / Decimal(10000))
            total_cost += fee
            total_slippage += slip
            gross += notional
            if order.side == "BUY":
                cash -= notional + fee + slip
                positions[order.instrument_id] = positions.get(order.instrument_id, 0) + order.quantity
            else:
                cash += notional - fee - slip
                positions[order.instrument_id] = positions.get(order.instrument_id, 0) - order.quantity
                if positions[order.instrument_id] == 0:
                    del positions[order.instrument_id]
        marked = cash + sum(quantity * prices.get(iid, 0) for iid, quantity in positions.items())
        projected = ProjectedPortfolio(mandate.client_id, cash, positions, marked, total_cost, total_slippage, gross)

        if cash < 0:
            reasons.append(f"CASH-01: projected cash is negative ({cash} paise), including transaction costs and slippage")
        if cash < mandate.minimum_liquidity_paise:
            self._directional(results, reasons, "CASH-02", Decimal(mandate.minimum_liquidity_paise - cash),
                              self._current_cash_severity(mandate, portfolio), "Projected cash is below client minimum liquidity")
        if any(quantity < 0 for quantity in positions.values()) and not self.rules.allow_short_selling:
            reasons.append("SHORT-02: projected state contains a negative position")
        for iid in sorted(set(portfolio.positions) | set(positions)):
            before_quantity = portfolio.positions.get(iid, 0)
            after_quantity = positions.get(iid, 0)
            self._directional(results, reasons, f"POSITION-01:{iid}",
                Decimal(max(0, after_quantity - self.rules.maximum_position_quantity)),
                Decimal(max(0, before_quantity - self.rules.maximum_position_quantity)),
                f"Position quantity for {iid} exceeds configured maximum {self.rules.maximum_position_quantity}")

        current_metrics = self._metrics(portfolio.cash_paise, portfolio.positions, prices, instrument_map, mandate)
        projected_metrics = self._metrics(cash, positions, prices, instrument_map, mandate)
        for rule_id, metric, before, limit, mode, label in self._metric_checks(current_metrics, projected_metrics, mandate):
            if mode == "max":
                after_severity = max(Decimal(0), metric - limit)
                before_severity = max(Decimal(0), before - limit)
            else:
                after_severity = max(Decimal(0), limit - metric)
                before_severity = max(Decimal(0), limit - before)
            self._directional(results, reasons, rule_id, after_severity, before_severity, label)

        current_issuer, current_sector = self._concentration(portfolio.cash_paise, portfolio.positions, prices, instrument_map)
        post_issuer, post_sector = self._concentration(cash, positions, prices, instrument_map)
        for key in sorted(set(current_issuer) | set(post_issuer)):
            before = current_issuer.get(key, Decimal(0))
            after = post_issuer.get(key, Decimal(0))
            self._directional(results, reasons, f"CONCENTRATION-ISSUER:{key}", max(Decimal(0), after - self.rules.maximum_issuer_concentration),
                max(Decimal(0), before - self.rules.maximum_issuer_concentration), f"Issuer concentration for {key} exceeds configured maximum")
        for key in sorted(set(current_sector) | set(post_sector)):
            before = current_sector.get(key, Decimal(0))
            after = post_sector.get(key, Decimal(0))
            self._directional(results, reasons, f"CONCENTRATION-SECTOR:{key}", max(Decimal(0), after - self.rules.maximum_sector_concentration),
                max(Decimal(0), before - self.rules.maximum_sector_concentration), f"Sector concentration for {key} exceeds configured maximum")

        if any(event.trading_session > trading_session for event in turnover_history):
            reasons.append("TURNOVER-01: turnover history contains an event after the evaluated trading session")
        turnover_used = sum((event.gross_notional_paise for event in turnover_history
                             if trading_session - self.rules.turnover_window_trading_sessions < event.trading_session <= trading_session), 0)
        window_amount = turnover_used + gross
        turnover_ratio = Decimal(window_amount) / Decimal(mandate.initial_investment_paise)
        if turnover_ratio > mandate.maximum_turnover:
            reasons.append(f"TURNOVER-02: rolling 252-session gross turnover {window_amount} paise / initial capital {mandate.initial_investment_paise} paise = {turnover_ratio}, above mandate limit {mandate.maximum_turnover}")
            results.append(RuleResult("TURNOVER-02", False, Decimal(turnover_used) / Decimal(mandate.initial_investment_paise), turnover_ratio,
                "Rolling gross buy-plus-sell turnover divided by initial invested capital exceeds client limit."))
        else:
            results.append(RuleResult("TURNOVER-02", True, Decimal(turnover_used) / Decimal(mandate.initial_investment_paise), turnover_ratio,
                "Rolling gross buy-plus-sell turnover is within the client limit."))
        allowed = not reasons and all(result.passed for result in results)
        return self._decision(allowed, mandate, portfolio, timestamp, projected, results, reasons)

    def validate_post_trade(self, mandate: ClientMandate, portfolio: PortfolioSnapshot,
                            instruments: Mapping[str, Instrument] | Sequence[Instrument],
                            observations: Sequence[MarketObservation], *, as_of: datetime,
                            trading_session: int | None = None,
                            turnover_history: Sequence[TurnoverEvent] = ()) -> ComplianceDecision:
        """Check an actual supplied state independently; no estimated order/cost projection."""
        instrument_map = dict(instruments) if isinstance(instruments, Mapping) else {item.instrument_id: item for item in instruments}
        reasons: list[str] = []
        results: list[RuleResult] = []
        prices, data_reasons = self._validated_prices(observations, instrument_map, as_of)
        reasons.extend(data_reasons)
        if portfolio.client_id != mandate.client_id:
            reasons.append("SNAPSHOT-01: mandate and portfolio client IDs must match")
        if portfolio.valuation_timestamp > as_of:
            reasons.append("SNAPSHOT-04: portfolio valuation timestamp is after validation timestamp")
        for iid, quantity in portfolio.positions.items():
            if iid not in instrument_map:
                reasons.append(f"INSTRUMENT-01: actual state contains unknown instrument {iid}")
                continue
            if iid in mandate.restricted_instruments:
                reasons.append(f"MANDATE-01: actual state contains restricted instrument {iid}")
            if mandate.permitted_instruments and iid not in mandate.permitted_instruments:
                reasons.append(f"MANDATE-02: actual state contains non-permitted instrument {iid}")
            if instrument_map[iid].liquidity_class not in self.rules.permitted_liquidity_classes:
                reasons.append(f"LIQUIDITY-01: actual holding {iid} has prohibited liquidity class {instrument_map[iid].liquidity_class}")
            if quantity < 0 and not self.rules.allow_short_selling:
                reasons.append(f"SHORT-02: actual state contains negative position {iid}")
            if quantity > self.rules.maximum_position_quantity:
                reasons.append(f"POSITION-01: actual quantity for {iid} exceeds maximum")
        missing = set(portfolio.positions) - prices.keys()
        if missing:
            reasons.extend(f"DATA-09: no valid fresh price for actual holding {iid}" for iid in sorted(missing))
        metrics = self._metrics(portfolio.cash_paise, portfolio.positions, prices, instrument_map, mandate)
        for rule_id, metric, _, limit, mode, label in self._metric_checks(metrics, metrics, mandate):
            severity = max(Decimal(0), metric - limit) if mode == "max" else max(Decimal(0), limit - metric)
            passed = severity == 0
            results.append(RuleResult(rule_id, passed, severity, severity, label))
            if not passed:
                reasons.append(f"{rule_id}: {label}; actual severity {severity}")
        issuer, sector = self._concentration(portfolio.cash_paise, portfolio.positions, prices, instrument_map)
        for key, amount in sorted(issuer.items()):
            severity = max(Decimal(0), amount - self.rules.maximum_issuer_concentration)
            results.append(RuleResult(f"CONCENTRATION-ISSUER:{key}", severity == 0, severity, severity, f"Actual issuer concentration for {key}"))
            if severity:
                reasons.append(f"CONCENTRATION-ISSUER:{key}: actual issuer concentration exceeds maximum by {severity}")
        for key, amount in sorted(sector.items()):
            severity = max(Decimal(0), amount - self.rules.maximum_sector_concentration)
            results.append(RuleResult(f"CONCENTRATION-SECTOR:{key}", severity == 0, severity, severity, f"Actual sector concentration for {key}"))
            if severity:
                reasons.append(f"CONCENTRATION-SECTOR:{key}: actual sector concentration exceeds maximum by {severity}")
        if trading_session is not None:
            if isinstance(trading_session, bool) or not isinstance(trading_session, int) or trading_session < 0:
                reasons.append("TURNOVER-01: trading_session must be a non-negative integer")
            elif any(event.trading_session > trading_session for event in turnover_history):
                reasons.append("TURNOVER-01: turnover history contains an event after the evaluated trading session")
            else:
                used = sum(event.gross_notional_paise for event in turnover_history
                           if trading_session - self.rules.turnover_window_trading_sessions < event.trading_session <= trading_session)
                ratio = Decimal(used) / Decimal(mandate.initial_investment_paise)
                passed = ratio <= mandate.maximum_turnover
                results.append(RuleResult("TURNOVER-02", passed, ratio, ratio, "Actual rolling gross turnover divided by initial invested capital."))
                if not passed:
                    reasons.append(f"TURNOVER-02: actual rolling turnover ratio {ratio} exceeds mandate limit {mandate.maximum_turnover}")
        marked = portfolio.cash_paise + sum(quantity * prices.get(iid, 0) for iid, quantity in portfolio.positions.items())
        state = ProjectedPortfolio(portfolio.client_id, portfolio.cash_paise, dict(portfolio.positions), marked, 0, 0, 0)
        return self._decision(not reasons and all(result.passed for result in results), mandate, portfolio, as_of, state, results, reasons)

    def _validated_prices(self, observations, instruments, as_of):
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        prices: dict[str, int] = {}
        reasons: list[str] = []
        seen: set[str] = set()
        for row in observations:
            if row.instrument_id not in instruments:
                reasons.append(f"DATA-01: unknown instrument in market observations: {row.instrument_id}")
            elif row.instrument_id in seen:
                reasons.append(f"DATA-02: duplicate price observations for {row.instrument_id}")
            else:
                seen.add(row.instrument_id)
                if row.observed_at > as_of:
                    reasons.append(f"DATA-03: future observation for {row.instrument_id}")
                elif row.available_at is None and self.rules.require_availability_timestamp:
                    reasons.append(f"DATA-04: missing availability timestamp for {row.instrument_id}")
                elif row.available_at is not None and row.available_at > as_of:
                    reasons.append(f"DATA-05: price for {row.instrument_id} was not yet available")
                elif (as_of - row.observed_at).total_seconds() > self.rules.max_price_age_seconds or QualityFlag.STALE in row.quality_flags:
                    reasons.append(f"DATA-06: stale price for {row.instrument_id}")
                elif QualityFlag.INVALID in row.quality_flags or QualityFlag.MISSING in row.quality_flags:
                    reasons.append(f"DATA-07: invalid or missing price for {row.instrument_id}")
                elif row.currency != "INR" or row.unit != "paise_per_unit" or isinstance(row.value, bool) or not isinstance(row.value, int) or row.value <= 0:
                    reasons.append(f"DATA-08: invalid price for {row.instrument_id}")
                else:
                    prices[row.instrument_id] = row.value
        return prices, reasons

    def _metrics(self, cash, positions, prices, instruments, mandate):
        total = cash + sum(quantity * prices.get(iid, 0) for iid, quantity in positions.items())
        if total <= 0:
            return {"total": total, "cash_paise": Decimal(cash), "cash_weight": Decimal(0), "equity": Decimal(0), "fixed_income": Decimal(0), "concentration": Decimal(0)}
        equity = fixed_income = Decimal(0)
        max_position = Decimal(0)
        for iid, quantity in positions.items():
            value = Decimal(quantity * prices.get(iid, 0))
            weight = value / Decimal(total)
            max_position = max(max_position, weight)
            instrument = instruments.get(iid)
            if instrument:
                if instrument.asset_class in {"EQUITY", "MUTUAL_FUND"}:
                    equity += weight
                elif instrument.asset_class in {"GOVERNMENT_SECURITY", "TREASURY_BILL"}:
                    fixed_income += weight
        return {"total": total, "cash_paise": Decimal(cash), "cash_weight": Decimal(cash) / Decimal(total), "equity": equity,
                "fixed_income": fixed_income, "concentration": max_position}

    def _metric_checks(self, before, after, mandate):
        return (
            ("EXPOSURE-EQUITY", after["equity"], before["equity"], mandate.maximum_equity_exposure, "max", "Maximum equity exposure exceeded"),
            ("EXPOSURE-FIXED-INCOME", after["fixed_income"], before["fixed_income"], mandate.minimum_fixed_income_exposure, "min", "Minimum fixed-income exposure not met"),
            ("CASH-02", after["cash_paise"], before["cash_paise"], Decimal(mandate.minimum_liquidity_paise), "min", "Minimum liquidity cash balance not met"),
            ("CONCENTRATION-INSTRUMENT", after["concentration"], before["concentration"], mandate.maximum_asset_concentration, "max", "Maximum individual instrument concentration exceeded"),
        )

    @staticmethod
    def _concentration(cash, positions, prices, instruments):
        total = cash + sum(quantity * prices.get(iid, 0) for iid, quantity in positions.items())
        issuer_values: dict[str, int] = {}
        sector_values: dict[str, int] = {}
        if total <= 0:
            return {}, {}
        for iid, quantity in positions.items():
            instrument = instruments.get(iid)
            if not instrument:
                continue
            value = quantity * prices.get(iid, 0)
            issuer_values[instrument.issuer] = issuer_values.get(instrument.issuer, 0) + value
            sector_values[instrument.sector] = sector_values.get(instrument.sector, 0) + value
        return ({key: Decimal(value) / Decimal(total) for key, value in issuer_values.items()},
                {key: Decimal(value) / Decimal(total) for key, value in sector_values.items()})

    def _current_cash_severity(self, mandate, portfolio):
        return max(Decimal(0), Decimal(mandate.minimum_liquidity_paise - portfolio.cash_paise))

    @staticmethod
    def _directional(results, reasons, rule_id, after, before, label):
        passed = after == 0 or after <= before
        remediated = before > 0 and after < before
        results.append(RuleResult(rule_id, passed, before, after, label, remediated))
        if not passed:
            reasons.append(f"{rule_id}: {label}; existing breach severity {before}, projected severity {after} (worsened)")

    def _decision(self, allowed, mandate, portfolio, timestamp, projected, results, reasons):
        represented = {result.rule_id for result in results}
        for reason in reasons:
            if ":" not in reason:
                continue
            rule_id = reason.split(":", 1)[0]
            if rule_id not in represented:
                results.append(RuleResult(rule_id, False, Decimal(0), Decimal(1), reason))
                represented.add(rule_id)
        return ComplianceDecision(allowed, mandate.client_id, portfolio.version, self.rules.version, timestamp,
                                  projected, tuple(results), tuple(reasons))
