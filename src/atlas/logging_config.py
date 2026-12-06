"""Small standard-library logging setup."""

import logging


def configure_logging(level: str = "INFO") -> None:
    normalized = level.upper()
    if normalized not in logging.getLevelNamesMapping():
        raise ValueError(f"invalid logging level: {level}")
    logging.basicConfig(level=normalized, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
