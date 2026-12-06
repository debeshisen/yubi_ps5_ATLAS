from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from atlas.backtest.accounting import (
    ActionCoverage, AccountingError, BacktestLedger, check_accounting_eligibility,
    transaction_fee_paise,
)
from atlas.market_data.bars import OHLCBar
from atlas.market_data.corporate_actions import CorporateAction

IST = ZoneInfo("Asia/Kolkata")
S0 = date(2026, 12, 1)
S1 = date(2026, 12, 2)
S2 = date(2026, 12, 3)
S3 = date(2026, 12, 4)


def moment(day, hour=10):
    return datetime.combine(day, time(hour, 0), IST)


def ledger(capital=10_000):
    return BacktestLedger("run-test", capital, funded_at=moment(S0, 8))


def action(kind, *, instrument="NSEEQ:TEST", effective=S1, available=None, new=None, old=None,
           cash=None, child=None, record=None, payment=None):
    return CorporateAction(
        instrument_id=instrument, action_type=kind, effective_date=effective,
        available_at=available or moment(S0, 9), ratio_new=new, ratio_old=old,
        cash_per_share_paise=cash, source_url="https://example.test/source.pdf",
        source_note="fixture with independently stated terms", child_instrument_id=child,
        record_date=record, payment_date=payment,
    )


def buy(account, qty=10, price=100):
    account.trade(event_id="buy-1", session=S0, occurred_at=moment(S0, 9),
                  instrument_id="NSEEQ:TEST", side="BUY", quantity=qty, price_paise=price)


def bar(iid="NSEEQ:TEST", *, session=S1, close=100, available=None, adjustment="unadjusted"):
    return OHLCBar(
        instrument_id=iid, session_date=session, open_paise=close, high_paise=close,
        low_paise=close, close_paise=close, volume=1000, trades=10, deliverable_quantity=500,
        observed_at=datetime.combine(session, time(15, 30), IST),
        available_at=available or moment(date.fromordinal(session.toordinal() + 1), 9),
        currency="INR", unit="paise_per_unit",
        source="fixture.unadjusted.eod", provenance={"price_adjustment_status": adjustment},
        raw_file_sha256="b" * 64,
    )


def test_initial_funding_buy_sell_and_cash_holdings_reconcile():
    account = ledger()
    assert account.cash_paise == 10_000 and account.holdings == {}
    buy(account)
    assert account.cash_paise == 9_000 and account.holdings == {"NSEEQ:TEST": 10}
    account.trade(event_id="sell-1", session=S1, occurred_at=moment(S1),
                  instrument_id="NSEEQ:TEST", side="SELL", quantity=2, price_paise=120, fee_paise=5)
    assert account.cash_paise == 9_235 and account.holdings == {"NSEEQ:TEST": 8}
    assert account.events[-1].payload["gross_notional_paise"] == 240


def test_cash_deposits_and_withdrawals_are_integer_paise_ledger_events():
    account = ledger()
    account.cash_flow(event_id="deposit", session=S0, occurred_at=moment(S0, 9),
                      amount_paise=500, reason="external deposit")
    account.cash_flow(event_id="withdrawal", session=S1, occurred_at=moment(S1),
                      amount_paise=-200, reason="external withdrawal")
    assert account.cash_paise == 10_300


def test_trade_rejects_negative_cash_and_oversell_without_partial_mutation():
    account = ledger(100)
    with pytest.raises(AccountingError, match="cash negative"):
        account.trade(event_id="too-large", session=S0, occurred_at=moment(S0, 9),
                      instrument_id="NSEEQ:TEST", side="BUY", quantity=2, price_paise=100)
    assert len(account.events) == 1
    with pytest.raises(AccountingError, match="exceeds available"):
        account.trade(event_id="oversell", session=S0, occurred_at=moment(S0, 9),
                      instrument_id="NSEEQ:TEST", side="SELL", quantity=1, price_paise=100)


def test_bonus_entitlement_and_post_action_nav_are_reconciled():
    account = ledger(); buy(account)
    bonus = action("BONUS", new=1, old=1)
    events = account.process_actions([bonus], session=S1, as_of=moment(S1, 23))
    assert len(events) == 1 and account.holdings["NSEEQ:TEST"] == 20
    result = account.value(session=S1, as_of=moment(S2), bars=[bar(close=50)])
    assert result.status == "AVAILABLE" and result.nav_paise == 10_000
    assert result.position_values_paise["NSEEQ:TEST"] == 1_000


def test_split_and_reverse_split_change_integer_quantity_exactly():
    account = ledger(); buy(account, qty=10)
    account.process_actions([action("SPLIT", new=2, old=1)], session=S1, as_of=moment(S1, 23))
    assert account.holdings["NSEEQ:TEST"] == 20
    reverse = ledger(); buy(reverse, qty=10)
    reverse.process_actions([action("SPLIT", new=1, old=2)], session=S1, as_of=moment(S1, 23))
    assert reverse.holdings["NSEEQ:TEST"] == 5


def test_fractional_share_action_fails_closed():
    account = ledger(); buy(account, qty=1)
    with pytest.raises(AccountingError, match="fractional"):
        account.process_actions([action("SPLIT", new=1, old=2)], session=S1, as_of=moment(S1, 23))
    assert account.holdings["NSEEQ:TEST"] == 1


def test_dividend_entitlement_and_payment_are_distinct_balance_movements():
    account = ledger(); buy(account)
    dividend = action("DIVIDEND", cash=25, effective=S1, record=S1, payment=S2)
    entitlement = account.process_actions([dividend], session=S1, as_of=moment(S1, 23))
    assert [e.event_type for e in entitlement] == ["DIVIDEND_ENTITLEMENT"]
    assert account.process_actions([dividend], session=S1, as_of=moment(S1, 23)) == ()
    assert account.cash_paise == 9_000 and account.receivables_paise == 250
    interim = account.value(session=S1, as_of=moment(S2), bars=[bar(session=S1)])
    assert interim.nav_paise == 10_250
    payment = account.process_actions([dividend], session=S2, as_of=moment(S2, 23))
    assert [e.event_type for e in payment] == ["DIVIDEND_PAYMENT"]
    assert account.cash_paise == 9_250 and account.receivables_paise == 0
    result = account.value(session=S2, as_of=moment(S3), bars=[bar(session=S2)])
    assert result.nav_paise == 10_250


def test_demerger_adds_only_sourced_child_entitlement_and_missing_child_mark_is_unavailable():
    account = ledger(); buy(account, qty=20)
    event = action("DEMERGER", instrument="NSEEQ:ITC", child="NSEEQ:ITCHOTELS", new=1, old=10)
    # Move test holding to the sourced parent instrument via a balanced trade.
    account.trade(event_id="buy-itc", session=S0, occurred_at=moment(S0, 9),
                  instrument_id="NSEEQ:ITC", side="BUY", quantity=20, price_paise=1)
    account.process_actions([event], session=S1, as_of=moment(S1, 23))
    assert account.holdings["NSEEQ:ITCHOTELS"] == 2
    result = account.value(session=S1, as_of=moment(S2), bars=[bar("NSEEQ:ITC", close=100)])
    assert result.status == "UNAVAILABLE" and result.nav_paise is None
    assert "NSEEQ:ITCHOTELS" in result.reasons[0]


def test_actual_sourced_itc_record_without_structured_ratio_is_blocked_not_guessed():
    account = ledger(); account.trade(event_id="buy-itc", session=S0, occurred_at=moment(S0, 9),
        instrument_id="NSEEQ:ITC", side="BUY", quantity=20, price_paise=1)
    sourced = action("DEMERGER", instrument="NSEEQ:ITC", child="NSEEQ:ITCHOTELS")
    with pytest.raises(AccountingError, match="entitlement terms are incomplete"):
        account.process_actions([sourced], session=S1, as_of=moment(S1, 23))
    assert "NSEEQ:ITCHOTELS" not in account.holdings


def test_future_action_is_not_applied_and_naive_availability_is_rejected():
    account = ledger(); buy(account)
    future = action("BONUS", new=1, old=1, available=moment(S2))
    assert account.process_actions([future], session=S1, as_of=moment(S1, 23)) == ()
    assert account.holdings["NSEEQ:TEST"] == 10
    with pytest.raises(ValueError, match="timezone-aware"):
        action("BONUS", new=1, old=1, available=datetime(2026, 12, 1, 9))
    with pytest.raises(ValueError, match="timezone-aware"):
        replace(action("BONUS", new=1, old=1), available_at=None)


def test_late_known_action_cannot_be_retroactively_applied_to_an_missed_date():
    account = ledger(); buy(account)
    late = action("BONUS", new=1, old=1, available=moment(S2))
    with pytest.raises(AccountingError, match="missed corporate-action"):
        account.process_actions([late], session=S2, as_of=moment(S2, 23))
    assert account.holdings["NSEEQ:TEST"] == 10


def test_duplicate_action_record_and_duplicate_ledger_event_rejected_but_replay_call_is_idempotent():
    account = ledger(); buy(account)
    bonus = action("BONUS", new=1, old=1)
    with pytest.raises(AccountingError, match="duplicate corporate action"):
        account.process_actions([bonus, bonus], session=S1, as_of=moment(S1, 23))
    applied = account.process_actions([bonus], session=S1, as_of=moment(S1, 23))
    assert account.process_actions([bonus], session=S1, as_of=moment(S1, 23)) == ()
    with pytest.raises(AccountingError, match="duplicate ledger event ID"):
        account.trade(event_id=applied[0].event_id, session=S1, occurred_at=moment(S1, 23),
                      instrument_id="NSEEQ:TEST", side="BUY", quantity=1, price_paise=1)


def test_hash_chain_replay_is_deterministic_and_tampering_is_detected():
    account = ledger(); buy(account)
    account.trade(event_id="sell", session=S1, occurred_at=moment(S1), instrument_id="NSEEQ:TEST",
                  side="SELL", quantity=1, price_paise=120)
    account.value(session=S1, as_of=moment(S2), bars=[bar(session=S1)])
    recovered = BacktestLedger.replay("run-test", account.events)
    recovered_again = BacktestLedger.replay("run-test", account.events)
    assert recovered.cash_paise == account.cash_paise
    assert recovered.holdings == account.holdings
    assert [e.event_hash for e in recovered.events] == [e.event_hash for e in recovered_again.events]
    with pytest.raises(TypeError):
        account.events[-1].payload["bars"]["NSEEQ:TEST"]["source"] = "tampered"
    tampered = list(account.events)
    tampered[1] = replace(tampered[1], payload={**tampered[1].payload, "quantity": 11})
    with pytest.raises(AccountingError, match="hash mismatch"):
        BacktestLedger.replay("run-test", tampered)


def test_unavailable_marks_prevent_nav_and_adjusted_prices_do_not_double_count_actions():
    account = ledger(); buy(account)
    unavailable = account.value(session=S1, as_of=moment(S1, 23), bars=[bar(available=moment(S2))])
    assert unavailable.status == "UNAVAILABLE" and unavailable.nav_paise is None
    assert account.valuations == (unavailable,)
    adjusted_account = ledger(); buy(adjusted_account)
    adjusted = adjusted_account.value(session=S1, as_of=moment(S2), bars=[bar(adjustment="adjusted")])
    assert adjusted.status == "UNAVAILABLE" and "missing eligible" in adjusted.reasons[0]


def test_duplicate_nav_session_is_rejected_and_nav_components_replay():
    account = ledger(); buy(account)
    result = account.value(session=S1, as_of=moment(S2), bars=[bar(close=125)])
    assert result.cash_paise == 9_000
    assert result.market_value_paise == 1_250 and result.receivables_paise == 0
    assert result.nav_paise == 10_250
    assert account.valuations == (result,)
    with pytest.raises(AccountingError, match="duplicate NAV"):
        account.value(session=S1, as_of=moment(S2), bars=[bar(close=125)])
    assert BacktestLedger.replay("run-test", account.events).valuations[0].nav_paise == 10_250


def test_incomplete_actions_and_itc_demerger_are_explicitly_blocked():
    demerger = action("DEMERGER", instrument="NSEEQ:ITC", child="NSEEQ:ITCHOTELS")
    result = check_accounting_eligibility(start_session=S0, end_session=S2,
        positions={"NSEEQ:ITC": 20}, actions=[demerger], coverage=ActionCoverage(),
        as_of=moment(S2), child_price_instruments=frozenset())
    assert result.status == "BLOCKED"
    assert any("complete dividend history" in reason for reason in result.reasons)
    assert any("ITC holding crosses sourced demerger" in reason for reason in result.reasons)
    assert any("structured entitlement ratio" in reason for reason in result.reasons)
    price_only = check_accounting_eligibility(start_session=S0, end_session=S0,
        positions={}, actions=[], coverage=ActionCoverage(), as_of=moment(S0),
        require_complete_total_return=False)
    assert price_only.status == "UNAVAILABLE"
    assert any("total-return result is unavailable" in reason for reason in price_only.reasons)


def test_fee_rounding_uses_integer_paise_half_up():
    assert transaction_fee_paise(100, Decimal("50")) == 1
    assert transaction_fee_paise(100, Decimal("0"), 3) == 3
