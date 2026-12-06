"""Read-only client mandate interpretation."""

from dataclasses import dataclass
from decimal import Decimal

from atlas.models import ClientMandate


@dataclass(frozen=True)
class ClientProfile:
    client_id: str
    risk_profile: str
    objective: str
    horizon_days: int
    liquidity_floor_paise: int
    equity_cap: Decimal
    fixed_income_floor: Decimal
    asset_concentration_cap: Decimal
    turnover_cap: Decimal
    permitted_instruments: tuple[str, ...]
    restricted_instruments: tuple[str, ...]
    reasons: tuple[str, ...]


class ClientProfilingAgent:
    def profile(self, mandate: ClientMandate) -> ClientProfile:
        reasons = (
            f"Risk profile is {mandate.risk_profile}.",
            f"Objective is {mandate.objective}; horizon is {mandate.horizon_days} days.",
            f"Minimum liquidity is {mandate.minimum_liquidity_paise} paise.",
            f"Mandate caps equity at {mandate.maximum_equity_exposure} and single-asset concentration at {mandate.maximum_asset_concentration}.",
        )
        return ClientProfile(mandate.client_id, mandate.risk_profile, mandate.objective, mandate.horizon_days,
                             mandate.minimum_liquidity_paise, mandate.maximum_equity_exposure,
                             mandate.minimum_fixed_income_exposure, mandate.maximum_asset_concentration,
                             mandate.maximum_turnover, tuple(sorted(mandate.permitted_instruments)),
                             tuple(sorted(mandate.restricted_instruments)), reasons)
