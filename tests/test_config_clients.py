from pathlib import Path

import pytest
import yaml

from atlas.clients import generate_client_mandates, instruments_from_settings
from atlas.config import load_settings


def test_config_and_instruments_validate(settings):
    assert settings.synthetic_client_count >= 50
    instruments = instruments_from_settings(settings)
    assert {item.currency for item in instruments} == {"INR"}
    assert {item.asset_class for item in instruments} >= {"EQUITY", "GOVERNMENT_SECURITY", "TREASURY_BILL", "MUTUAL_FUND", "REIT", "INVIT"}


def test_generation_is_seeded_and_produces_at_least_50(settings):
    first = generate_client_mandates(settings)
    second = generate_client_mandates(settings)
    assert len(first) >= 50
    assert first == second
    assert len({client.client_id for client in first}) == len(first)
    assert {client.risk_profile for client in first} == {"Conservative", "Moderate", "Aggressive"}
    assert all(isinstance(client.initial_investment_paise, int) for client in first)
    assert generate_client_mandates(settings, seed=10) != first


def test_invalid_configuration_has_specific_error(tmp_path: Path):
    bad_path = tmp_path / "bad.yaml"
    bad_path.write_text(yaml.safe_dump({"simulation": {"seed": 1}}), encoding="utf-8")
    with pytest.raises(ValueError, match="missing configuration section"):
        load_settings(bad_path)


def test_invalid_yaml_is_reported(tmp_path: Path):
    bad_path = tmp_path / "bad.yaml"
    bad_path.write_text("simulation: [", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid YAML"):
        load_settings(bad_path)
