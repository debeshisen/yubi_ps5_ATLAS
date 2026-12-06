"""Exact financial primitives. Amounts are integer paise; floats are rejected."""

from decimal import Decimal, ROUND_HALF_UP, localcontext

Paise = int
PAISE_PER_RUPEE = 100


def _reject_float(value: object, name: str) -> None:
    if isinstance(value, float):
        raise TypeError(f"{name} cannot be a float; use int, Decimal, or str")


def rupees_to_paise(rupees: int | Decimal | str) -> Paise:
    """Convert rupees to paise, rounding half-up to the nearest paise."""
    _reject_float(rupees, "money")
    with localcontext() as context:
        context.prec = 50
        try:
            amount = Decimal(rupees)
        except Exception as exc:
            raise ValueError(f"invalid rupee amount: {rupees!r}") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError("rupee amount must be finite and non-negative")
        return int((amount * PAISE_PER_RUPEE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def paise_to_rupees(paise: Paise) -> Decimal:
    """Convert non-negative integer paise to exact Decimal rupees."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError("paise must be an integer")
    if paise < 0:
        raise ValueError("paise must be non-negative")
    return Decimal(paise) / Decimal(PAISE_PER_RUPEE)


def apply_ratio(paise: Paise, ratio: Decimal | str | int) -> Paise:
    """Apply a non-negative Decimal ratio and round half-up to whole paise."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError("paise must be an integer")
    if paise < 0:
        raise ValueError("paise must be non-negative")
    _reject_float(ratio, "ratio")
    try:
        rate = Decimal(ratio)
    except Exception as exc:
        raise ValueError(f"invalid ratio: {ratio!r}") from exc
    if not rate.is_finite() or rate < 0:
        raise ValueError("ratio must be finite and non-negative")
    with localcontext() as context:
        context.prec = 50
        return int((Decimal(paise) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
