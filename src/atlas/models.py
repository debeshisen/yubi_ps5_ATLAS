"""Validated, immutable core domain contracts for Phase 1."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal

from atlas.money import Paise

RiskProfile = Literal["Conservative", "Moderate", "Aggressive"]
OrderSide = Literal["BUY", "SELL"]
OrderType = Literal["MARKET"]
ExecutionStatus = Literal["PENDING", "FILLED", "PARTIAL", "REJECTED", "FAILED"]
_RISK_PROFILES = {"Conservative", "Moderate", "Aggressive"}
_ASSET_CLASSES = {"EQUITY", "GOVERNMENT_SECURITY", "TREASURY_BILL", "MUTUAL_FUND", "REIT", "INVIT", "INDEX", "MACRO_SERIES"}


def _nonempty(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _paise(value: int, name: str, *, allow_zero: bool = True) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be integer paise")
    if value < 0 or (not allow_zero and value == 0):
        raise ValueError(f"{name} must be {'positive' if not allow_zero else 'non-negative'}")


def _ratio(value: Decimal, name: str, *, allow_one: bool = True) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal")
    if not value.is_finite() or value < 0 or value > 1 or (not allow_one and value == 1):
        raise ValueError(f"{name} must be in [0, 1]{' (exclusive at 1)' if not allow_one else ''}")


@dataclass(frozen=True)
class ClientMandate:
    client_id: str
    initial_investment_paise: Paise
    objective: str
    risk_profile: RiskProfile
    horizon_days: int
    minimum_liquidity_paise: Paise
    maximum_equity_exposure: Decimal
    minimum_fixed_income_exposure: Decimal
    maximum_asset_concentration: Decimal
    permitted_instruments: frozenset[str] = field(default_factory=frozenset)
    restricted_instruments: frozenset[str] = field(default_factory=frozenset)
    maximum_turnover: Decimal = Decimal("1")
    rebalance_frequency_days: int = 21

    def __post_init__(self) -> None:
        _nonempty(self.client_id, "client_id")
        _nonempty(self.objective, "objective")
        _paise(self.initial_investment_paise, "initial_investment_paise", allow_zero=False)
        _paise(self.minimum_liquidity_paise, "minimum_liquidity_paise")
        if self.minimum_liquidity_paise > self.initial_investment_paise:
            raise ValueError("minimum liquidity cannot exceed initial investment")
        if self.risk_profile not in _RISK_PROFILES:
            raise ValueError(f"unsupported risk_profile: {self.risk_profile!r}")
        for name in ("maximum_equity_exposure", "minimum_fixed_income_exposure", "maximum_asset_concentration", "maximum_turnover"):
            _ratio(getattr(self, name), name)
        if self.horizon_days <= 0 or isinstance(self.horizon_days, bool):
            raise ValueError("horizon_days must be a positive integer")
        if self.rebalance_frequency_days <= 0 or isinstance(self.rebalance_frequency_days, bool):
            raise ValueError("rebalance_frequency_days must be a positive integer")
        if self.maximum_equity_exposure + self.minimum_fixed_income_exposure > Decimal(1):
            raise ValueError("equity maximum and fixed-income minimum cannot jointly exceed total portfolio value")
        for ids, label in ((self.permitted_instruments, "permitted"), (self.restricted_instruments, "restricted")):
            if any(not isinstance(i, str) or not i.strip() for i in ids):
                raise ValueError(f"{label}_instruments must contain non-empty IDs")
        if self.permitted_instruments & self.restricted_instruments:
            raise ValueError("an instrument cannot be both permitted and restricted")


@dataclass(frozen=True)
class Instrument:
    instrument_id: str
    asset_class: str
    currency: str
    lot_size: int
    liquidity_class: str
    issuer: str
    sector: str
    provenance: str = "synthetic_definition"
    market_unit: str = ""

    def __post_init__(self) -> None:
        for name in ("instrument_id", "asset_class", "currency", "liquidity_class", "issuer", "sector", "provenance"):
            _nonempty(getattr(self, name), name)
        if self.asset_class not in _ASSET_CLASSES:
            raise ValueError(f"unsupported Indian-market asset_class: {self.asset_class!r}")
        if self.market_unit and not self.market_unit.strip():
            raise ValueError("market_unit must be empty or non-empty text")
        if self.asset_class == "INDEX":
            if self.currency != "INDEX" or self.market_unit != "index_points":
                raise ValueError("index instruments require currency INDEX and market_unit index_points")
        elif self.asset_class == "MACRO_SERIES":
            if self.currency not in {"INR", "DATA"} or not self.market_unit:
                raise ValueError("macro series require INR or DATA currency and an explicit market_unit")
        elif self.currency != "INR":
            raise ValueError("portfolio instruments must be denominated in INR")
        if isinstance(self.lot_size, bool) or not isinstance(self.lot_size, int) or self.lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")


@dataclass(frozen=True)
class PortfolioSnapshot:
    client_id: str
    version: int
    cash_paise: Paise
    positions: dict[str, int]
    valuation_timestamp: datetime

    def __post_init__(self) -> None:
        _nonempty(self.client_id, "client_id")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 0:
            raise ValueError("version must be a non-negative integer")
        _paise(self.cash_paise, "cash_paise")
        if not isinstance(self.valuation_timestamp, datetime):
            raise TypeError("valuation_timestamp must be datetime")
        if self.valuation_timestamp.tzinfo is None:
            raise ValueError("valuation_timestamp must be timezone-aware")
        if any(not isinstance(k, str) or not k.strip() or isinstance(q, bool) or not isinstance(q, int) or q < 0 for k, q in self.positions.items()):
            raise ValueError("positions require non-empty instrument IDs and non-negative integer quantities")
        object.__setattr__(self, "positions", dict(self.positions))


@dataclass(frozen=True)
class Order:
    instrument_id: str
    side: OrderSide
    quantity: int
    order_type: OrderType = "MARKET"
    order_id: str = ""

    def __post_init__(self) -> None:
        _nonempty(self.instrument_id, "instrument_id")
        if self.side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        if self.order_type != "MARKET":
            raise ValueError("Phase 1 supports MARKET orders only")
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int) or self.quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if not isinstance(self.order_id, str) or (self.order_id and not self.order_id.strip()):
            raise ValueError("order_id must be a string and empty or non-empty text")


@dataclass(frozen=True)
class Proposal:
    client_id: str
    expected_snapshot_version: int
    decision_timestamp: datetime
    orders: tuple[Order, ...]
    agent: str
    rationale: str
    proposal_id: str = ""

    def __post_init__(self) -> None:
        _nonempty(self.client_id, "client_id")
        _nonempty(self.agent, "agent")
        _nonempty(self.rationale, "rationale")
        if isinstance(self.expected_snapshot_version, bool) or not isinstance(self.expected_snapshot_version, int) or self.expected_snapshot_version < 0:
            raise ValueError("expected_snapshot_version must be a non-negative integer")
        if not isinstance(self.decision_timestamp, datetime) or self.decision_timestamp.tzinfo is None:
            raise ValueError("decision_timestamp must be a timezone-aware datetime")
        if not isinstance(self.orders, tuple) or not self.orders or any(not isinstance(order, Order) for order in self.orders):
            raise ValueError("orders must be a non-empty tuple of Order values")
        if not isinstance(self.proposal_id, str) or (self.proposal_id and not self.proposal_id.strip()):
            raise ValueError("proposal_id must be a string and empty or non-empty text")


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    filled_quantities: dict[str, int]
    transaction_cost_paise: Paise
    slippage_paise: Paise
    resulting_snapshot_version: int | None
    ledger_event_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    client_id: str = ""
    proposal_id: str = ""
    original_snapshot_version: int | None = None
    order_statuses: dict[str, str] = field(default_factory=dict)
    unfilled_quantities: dict[str, int] = field(default_factory=dict)
    average_execution_prices_paise: dict[str, int] = field(default_factory=dict)
    itemized_costs: dict[str, dict[str, int]] = field(default_factory=dict)
    compliance_decisions: tuple[object, ...] = ()
    turnover_before_paise: int = 0
    turnover_after_paise: int = 0
    execution_timestamp: datetime | None = None
    replayed_idempotently: bool = False

    def __post_init__(self) -> None:
        if self.status not in ("PENDING", "FILLED", "PARTIAL", "REJECTED", "FAILED"):
            raise ValueError(f"unsupported execution status: {self.status!r}")
        for name, values in (("filled_quantities", self.filled_quantities),):
            if any(not k or isinstance(q, bool) or not isinstance(q, int) or q < 0 for k, q in values.items()):
                raise ValueError(f"{name} must contain non-negative integer quantities")
        _paise(self.transaction_cost_paise, "transaction_cost_paise")
        _paise(self.slippage_paise, "slippage_paise")
        if self.resulting_snapshot_version is not None and (isinstance(self.resulting_snapshot_version, bool) or not isinstance(self.resulting_snapshot_version, int) or self.resulting_snapshot_version < 0):
            raise ValueError("resulting_snapshot_version must be None or a non-negative integer")
        object.__setattr__(self, "filled_quantities", dict(self.filled_quantities))
        object.__setattr__(self, "order_statuses", dict(self.order_statuses))
        object.__setattr__(self, "unfilled_quantities", dict(self.unfilled_quantities))
        object.__setattr__(self, "average_execution_prices_paise", dict(self.average_execution_prices_paise))
        object.__setattr__(self, "itemized_costs", {key: dict(value) for key, value in self.itemized_costs.items()})
