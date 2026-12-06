"""Provider abstraction used by downstream simulation components."""

from datetime import datetime
from typing import Protocol, Sequence

from atlas.market_data.models import MarketObservation


class MarketDataProvider(Protocol):
    """Read observations available at a requested decision timestamp."""

    def observations(self, instrument_ids: Sequence[str], *, as_of: datetime) -> tuple[MarketObservation, ...]:
        """Return only observations whose availability is no later than ``as_of``."""

