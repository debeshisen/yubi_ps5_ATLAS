from decimal import Decimal

import pytest

from atlas.money import apply_ratio, paise_to_rupees, rupees_to_paise


def test_rupees_paise_round_trip_exact():
    assert rupees_to_paise("123.45") == 12345
    assert paise_to_rupees(12345) == Decimal("123.45")


def test_rupees_round_half_up_to_paise():
    assert rupees_to_paise("0.005") == 1
    assert rupees_to_paise("0.004") == 0


def test_ratio_rounds_half_up_without_float():
    assert apply_ratio(1, Decimal("0.5")) == 1
    assert apply_ratio(3, "0.5") == 2


@pytest.mark.parametrize("value", [1.25, float("nan"), float("inf")])
def test_reject_float_money(value):
    with pytest.raises(TypeError):
        rupees_to_paise(value)


def test_reject_invalid_paise_and_ratio():
    with pytest.raises(TypeError):
        paise_to_rupees(1.0)
    with pytest.raises(ValueError):
        paise_to_rupees(-1)
    with pytest.raises(TypeError):
        apply_ratio(100, 0.1)
    with pytest.raises(ValueError):
        apply_ratio(100, "NaN")
