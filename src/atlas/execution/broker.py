"""Deterministic broker simulation returning tentative fills without state mutation."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from atlas.compliance.rules import CostModel
from atlas.models import Instrument, Order, Proposal
from atlas.money import apply_ratio


@dataclass(frozen=True)
class TentativeFill:
    order_id: str
    instrument_id: str
    side: str
    quantity: int
    reference_price_paise: int
    execution_price_paise: int
    gross_notional_paise: int
    reference_notional_paise: int
    fee_paise: int
    slippage_paise: int
    cash_movement_paise: int


@dataclass(frozen=True)
class BrokerOrderResult:
    order_id: str
    instrument_id: str
    requested_quantity: int
    filled_quantity: int
    unfilled_quantity: int
    status: str
    residual_status: str
    reason: str
    fill: TentativeFill | None


class BrokerSimulator:
    """No network or real brokerage; fill outcomes are controlled by configuration."""

    def __init__(self, instruments: Mapping[str, Instrument], cost_model: CostModel, *,
                 max_fill_quantities: Mapping[str, int] | None = None,
                 rejected_order_ids: Sequence[str] = (), rejected_instruments: Sequence[str] = ()):
        self.instruments = dict(instruments)
        self.cost_model = cost_model
        self.max_fill_quantities = dict(max_fill_quantities or {})
        self.rejected_order_ids = frozenset(rejected_order_ids)
        self.rejected_instruments = frozenset(rejected_instruments)
        for key, quantity in self.max_fill_quantities.items():
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 0:
                raise ValueError(f"max fill for {key} must be a non-negative integer")

    def simulate(self, proposal: Proposal, prices: Mapping[str, int], order_ids: Mapping[int, str]) -> tuple[BrokerOrderResult, ...]:
        results = []
        slip_ratio = self.cost_model.slippage_bps / Decimal(10_000)
        fee_ratio = self.cost_model.transaction_cost_bps / Decimal(10_000)
        for index, order in enumerate(proposal.orders):
            order_id = order_ids[index]
            instrument = self.instruments[order.instrument_id]
            reference_price = prices[order.instrument_id]
            if order_id in self.rejected_order_ids or order.instrument_id in self.rejected_instruments:
                results.append(BrokerOrderResult(order_id, order.instrument_id, order.quantity, 0, order.quantity,
                    "REJECTED", "CANCELLED", "simulated broker rejection", None))
                continue
            max_fill = self.max_fill_quantities.get(order_id, self.max_fill_quantities.get(order.instrument_id, order.quantity))
            fill_quantity = min(order.quantity, max_fill)
            fill_quantity -= fill_quantity % instrument.lot_size
            if fill_quantity <= 0:
                results.append(BrokerOrderResult(order_id, order.instrument_id, order.quantity, 0, order.quantity,
                    "REJECTED", "CANCELLED", "configured fill is below one valid lot", None))
                continue
            unit_slippage = apply_ratio(reference_price, slip_ratio)
            execution_price = reference_price + unit_slippage if order.side == "BUY" else max(1, reference_price - unit_slippage)
            reference_notional = fill_quantity * reference_price
            gross = fill_quantity * execution_price
            slippage = abs(gross - reference_notional)
            fee = max(apply_ratio(gross, fee_ratio), self.cost_model.minimum_cost_paise)
            cash_movement = -(gross + fee) if order.side == "BUY" else gross - fee
            fill = TentativeFill(order_id, order.instrument_id, order.side, fill_quantity, reference_price,
                execution_price, gross, reference_notional, fee, slippage, cash_movement)
            unfilled = order.quantity - fill_quantity
            results.append(BrokerOrderResult(order_id, order.instrument_id, order.quantity, fill_quantity,
                unfilled, "FILLED" if unfilled == 0 else "PARTIAL", "CANCELLED" if unfilled else "NONE",
                "" if unfilled == 0 else "unfilled residual cancelled by simulation policy", fill))
        return tuple(results)
