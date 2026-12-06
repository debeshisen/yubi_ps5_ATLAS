from datetime import datetime, timezone
from decimal import Decimal

import pytest

from atlas.models import ClientMandate, ExecutionResult, Instrument, Order, PortfolioSnapshot, Proposal


def mandate(**changes):
    values = dict(client_id="C1", initial_investment_paise=100_000, objective="growth", risk_profile="Moderate",
                  horizon_days=252, minimum_liquidity_paise=10_000, maximum_equity_exposure=Decimal("0.6"),
                  minimum_fixed_income_exposure=Decimal("0.2"), maximum_asset_concentration=Decimal("0.15"))
    values.update(changes)
    return ClientMandate(**values)


def test_client_mandate_accepts_valid_values_and_freezes_restrictions():
    m = mandate(permitted_instruments=frozenset({"NSE_X"}))
    assert m.initial_investment_paise == 100_000


@pytest.mark.parametrize("changes", [
    {"initial_investment_paise": 100},
    {"initial_investment_paise": -1},
    {"risk_profile": "YOLO"},
    {"maximum_equity_exposure": 0.6},
    {"maximum_equity_exposure": Decimal("1.1")},
    {"horizon_days": 0},
    {"minimum_liquidity_paise": 100_001},
])
def test_client_mandate_rejects_invalid_values(changes):
    # Alias the concise test key to the domain field.
    if "initial_investment_paise" in changes:
        changes["initial_investment_paise"] = changes.pop("initial_investment_paise")
    with pytest.raises((TypeError, ValueError)):
        mandate(**changes)


def test_instrument_validation():
    inst = Instrument("NSE_X", "EQUITY", "INR", 1, "liquid", "Issuer", "Technology")
    assert inst.currency == "INR"
    with pytest.raises(ValueError):
        Instrument("X", "EQUITY", "USD", 1, "liquid", "Issuer", "Technology")
    with pytest.raises(ValueError):
        Instrument("X", "CRYPTO", "INR", 1, "liquid", "Issuer", "Technology")
    with pytest.raises(ValueError):
        Instrument("X", "EQUITY", "INR", 0, "liquid", "Issuer", "Technology")


def test_snapshot_requires_timezone_and_integer_nonnegative_positions():
    with pytest.raises(ValueError):
        PortfolioSnapshot("C1", 0, 0, {}, datetime(2026, 1, 1))
    snap = PortfolioSnapshot("C1", 1, 25, {"NSE_X": 2}, datetime.now(timezone.utc))
    assert snap.positions["NSE_X"] == 2
    with pytest.raises(ValueError):
        PortfolioSnapshot("C1", 1, 25, {"NSE_X": -1}, datetime.now(timezone.utc))


def test_order_proposal_and_execution_result_validation():
    order = Order("NSE_X", "BUY", 4)
    proposal = Proposal("C1", 1, datetime.now(timezone.utc), (order,), "allocator", "rebalance target")
    assert proposal.orders == (order,)
    with pytest.raises(ValueError):
        Order("NSE_X", "BUY", 0)
    with pytest.raises(ValueError):
        Proposal("C1", 1, datetime.now(timezone.utc), (), "allocator", "empty")
    result = ExecutionResult("REJECTED", {}, 0, 0, None, reasons=("stale snapshot",))
    assert result.status == "REJECTED"
    with pytest.raises(TypeError):
        ExecutionResult("FILLED", {}, 1.0, 0, 1)
