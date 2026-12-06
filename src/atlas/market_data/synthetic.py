"""Seeded synthetic price generator. It creates no historical market data."""

import random
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Mapping, Sequence

from atlas.market_data.models import MarketObservation, MarketSeries, ObservationKind, QualityFlag
from atlas.models import Instrument


class SyntheticMarketDataProvider:
    """Generate reproducible, explicitly synthetic INR observations for configured instruments."""

    def __init__(
        self,
        instruments: Sequence[Instrument],
        *,
        seed: int,
        annual_volatility: Mapping[str, Decimal | str] | None = None,
        correlation: Mapping[tuple[str, str], Decimal | str] | None = None,
        annual_drift: Mapping[str, Decimal | str] | None = None,
        starting_price_paise: Mapping[str, int] | None = None,
        sessions_per_year: int = 252,
    ) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("seed must be an integer")
        if sessions_per_year <= 0:
            raise ValueError("sessions_per_year must be positive")
        self.instruments = {item.instrument_id: item for item in instruments}
        if not self.instruments:
            raise ValueError("at least one instrument is required")
        self.seed = seed
        self.sessions_per_year = sessions_per_year
        self.annual_volatility = {iid: self._decimal((annual_volatility or {}).get(iid, self._default_vol(item.asset_class)), f"volatility {iid}") for iid, item in self.instruments.items()}
        self.annual_drift = {iid: self._decimal((annual_drift or {}).get(iid, "0.05"), f"drift {iid}") for iid in self.instruments}
        if any(value < 0 for value in self.annual_volatility.values()):
            raise ValueError("annual volatility must be non-negative")
        if any(value < 0 for value in self.annual_drift.values()):
            raise ValueError("annual drift must be non-negative")
        self.correlation = dict(correlation or {})
        self.starting_price_paise = dict(starting_price_paise or {})
        for iid, price in self.starting_price_paise.items():
            if iid not in self.instruments:
                raise KeyError(f"unknown starting-price instrument: {iid}")
            if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
                raise ValueError(f"starting price for {iid} must be positive integer paise")

    @staticmethod
    def _decimal(value: Decimal | str | int, label: str) -> Decimal:
        if isinstance(value, float):
            raise TypeError(f"{label} must not be a float; provide Decimal or string")
        result = Decimal(value)
        if not result.is_finite():
            raise ValueError(f"{label} must be finite")
        return result

    @staticmethod
    def _default_vol(asset_class: str) -> str:
        return {
            "EQUITY": "0.20",
            "GOVERNMENT_SECURITY": "0.06",
            "TREASURY_BILL": "0.01",
            "MUTUAL_FUND": "0.16",
            "REIT": "0.22",
            "INVIT": "0.18",
        }.get(asset_class, "0.15")

    def _validate_correlation(self) -> None:
        # Validate the supported one-factor pair specification; each instrument may
        # participate in at most one pair so generated correlations are unambiguous.
        paired: set[str] = set()
        for (left, right), raw in self.correlation.items():
            if left not in self.instruments or right not in self.instruments:
                raise KeyError(f"correlation references unknown instrument pair {left}/{right}")
            if left == right:
                if self._decimal(raw, "correlation") != 1:
                    raise ValueError("self-correlation must equal 1")
                continue
            rho = self._decimal(raw, f"correlation {left}/{right}")
            if rho < -1 or rho > 1:
                raise ValueError("correlation must be in [-1, 1]")
            if left in paired or right in paired:
                raise ValueError("each instrument may appear in at most one non-self correlation pair")
            paired.update((left, right))

    def generate(self, sessions: Sequence[datetime]) -> MarketSeries:
        if not sessions:
            raise ValueError("sessions must not be empty")
        self._validate_correlation()
        normalized = tuple(sessions)
        if any(not isinstance(x, datetime) or x.tzinfo is None or x.utcoffset() is None for x in normalized):
            raise ValueError("sessions must contain timezone-aware datetimes")
        if tuple(sorted(set(normalized))) != normalized:
            raise ValueError("sessions must be unique and strictly increasing")
        observations: list[MarketObservation] = []
        rng = random.Random(self.seed)
        ids = sorted(self.instruments)
        independent = {iid: [Decimal(str(rng.gauss(0, 1))) for _ in normalized] for iid in ids}
        pair_map: dict[str, tuple[str, Decimal]] = {}
        for (left, right), raw in self.correlation.items():
            if left != right:
                pair_map[left] = (right, self._decimal(raw, f"correlation {left}/{right}"))
        innovations: dict[str, list[Decimal]] = {}
        for iid in ids:
            if iid not in pair_map:
                innovations[iid] = independent[iid]
            else:
                peer, rho = pair_map[iid]
                orthogonal = Decimal(str((1 - float(rho * rho)) ** 0.5))
                innovations[iid] = [rho * independent[peer][i] + orthogonal * independent[iid][i] for i in range(len(normalized))]
        for iid, instrument in sorted(self.instruments.items()):
            price = self.starting_price_paise.get(iid, 100_000)
            for index, session in enumerate(normalized):
                daily_return = self.annual_drift[iid] / Decimal(self.sessions_per_year) + self.annual_volatility[iid] * innovations[iid][index] / Decimal(self.sessions_per_year).sqrt()
                price_decimal = Decimal(price) * (Decimal(1) + daily_return)
                price = max(1, int(price_decimal.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
                available = session + timedelta(hours=7)  # synthetic end-of-session publication delay assumption
                observations.append(MarketObservation(
                    instrument_id=iid,
                    observed_at=session,
                    available_at=available,
                    value=price,
                    currency="INR",
                    unit="paise_per_unit",
                    source="atlas.synthetic.v1",
                    kind=ObservationKind.SYNTHETIC,
                    provenance={"generator": "atlas.synthetic.v1", "seed": str(self.seed), "assumption": "seeded synthetic geometric-return process", "instrument_asset_class": instrument.asset_class},
                    quality_flags=frozenset({QualityFlag.SYNTHETIC}),
                ))
        series = MarketSeries(tuple(observations), "atlas.synthetic.v1", ObservationKind.SYNTHETIC,
                              {"seed": str(self.seed), "sessions": str(len(normalized)), "price_unit": "integer paise per unit", "historical": "false"})
        self._series = series
        return series

    def observations(self, instrument_ids: Sequence[str], *, as_of: datetime) -> tuple[MarketObservation, ...]:
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        if not hasattr(self, "_series"):
            raise RuntimeError("generate(sessions) must be called before querying the synthetic provider")
        ids = set(instrument_ids)
        unknown = ids - self.instruments.keys()
        if unknown:
            raise KeyError(f"unknown instrument IDs: {', '.join(sorted(unknown))}")
        return tuple(row for row in self._series.observations if row.instrument_id in ids and row.observed_at <= as_of and row.available_at is not None and row.available_at <= as_of)
