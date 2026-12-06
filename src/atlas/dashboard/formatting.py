"""Display formatting helpers; they never convert presentation values to accounting inputs."""
from __future__ import annotations

from decimal import Decimal


def format_inr_paise(value: int | None) -> str:
    if value is None:
        return "Unavailable"
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("INR display values must be integer paise")
    sign = "−" if value < 0 else ""
    rupees, paise = divmod(abs(value), 100)
    digits = str(rupees)
    if len(digits) > 3:
        groups = [digits[-3:]]
        prefix = digits[:-3]
        while prefix:
            groups.insert(0, prefix[-2:])
            prefix = prefix[:-2]
        grouped = ",".join(groups)
    else:
        grouped = digits
    return f"{sign}₹{grouped}.{paise:02d}"


def format_ratio(value: int | float | Decimal | None, digits: int = 2) -> str:
    if value is None:
        return "Unavailable"
    return f"{float(value) * 100:.{digits}f}%"


def metric_record(value: object) -> dict:
    if not isinstance(value, dict):
        return {"value": None, "status": "UNAVAILABLE", "reason": "Metric record is missing or malformed"}
    return value
