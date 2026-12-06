"""Deterministic synthetic Indian-market client mandate generation."""

import random
from decimal import Decimal

from atlas.config import Settings
from atlas.models import ClientMandate, Instrument

_PROFILES = ("Conservative", "Moderate", "Aggressive")
_OBJECTIVES = {
    "Conservative": ("capital_preservation", "income_and_liquidity"),
    "Moderate": ("balanced_growth", "income_and_growth"),
    "Aggressive": ("long_term_growth", "growth_with_high_risk_tolerance"),
}


def instruments_from_settings(settings: Settings) -> tuple[Instrument, ...]:
    return tuple(Instrument(**item) for item in settings.instruments)


def generate_client_mandates(settings: Settings, *, seed: int | None = None) -> tuple[ClientMandate, ...]:
    """Generate repeatable synthetic client mandates; no prices or market history are fabricated."""
    rng = random.Random(settings.seed if seed is None else seed)
    mandates = []
    profile_names = tuple(sorted(settings.risk_profiles, key=_PROFILES.index))
    for index in range(settings.synthetic_client_count):
        profile = profile_names[index % len(profile_names)]
        rule = settings.risk_profiles[profile]
        capital_range = settings.initial_investment_max_paise - settings.initial_investment_min_paise
        capital = settings.initial_investment_min_paise + (rng.randrange(capital_range + 1) if capital_range else 0)
        liquidity = capital * rng.randint(5, 20) // 100
        permitted = frozenset(inst["instrument_id"] for inst in settings.instruments)
        mandates.append(ClientMandate(
            client_id=f"ATLAS-{index + 1:04d}",
            initial_investment_paise=capital,
            objective=rng.choice(_OBJECTIVES[profile]),
            risk_profile=profile,
            horizon_days=settings.horizon_days,
            minimum_liquidity_paise=liquidity,
            maximum_equity_exposure=Decimal(rule["maximum_equity_exposure"]),
            minimum_fixed_income_exposure=Decimal(rule["minimum_fixed_income_exposure"]),
            maximum_asset_concentration=Decimal(rule["maximum_asset_concentration"]),
            permitted_instruments=permitted,
            maximum_turnover=Decimal(rule["maximum_turnover"]),
            rebalance_frequency_days=settings.rebalance_frequency_days,
        ))
    return tuple(mandates)
