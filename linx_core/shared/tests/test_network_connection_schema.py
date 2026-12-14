"""Validação de ``base_url`` de conexões southbound contra SSRF (#376)."""

import pytest
from pydantic import ValidationError

from linx_shared.schemas.network_connection import (
    validate_provider_base_url,
    validate_provider_config,
)


def _ttn_config(base_url: str) -> dict:
    return {
        "base_url": base_url,
        "api_key": "secret",
        "application_id": "app-1",
    }


@pytest.mark.parametrize(
    "base_url",
    [
        "https://eu1.cloud.thethings.network",
        "https://api.everynet.com/",
        "https://8.8.8.8",
        "https://[2001:4860:4860::8888]",
    ],
)
def test_accepts_https_public_hosts(base_url):
    assert validate_provider_base_url(base_url) == base_url


@pytest.mark.parametrize(
    "base_url",
    [
        "http://eu1.cloud.thethings.network",
        "ftp://eu1.cloud.thethings.network",
        "eu1.cloud.thethings.network",
        "https://",
        "https://user:pass@eu1.cloud.thethings.network",
    ],
)
def test_rejects_non_https_or_malformed_urls(base_url):
    with pytest.raises(ValueError):
        validate_provider_base_url(base_url)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://localhost",
        "https://service.localhost",
        "https://metadata.google.internal",
        "https://127.0.0.1",
        "https://10.0.0.10",
        "https://172.16.0.10",
        "https://192.168.1.10",
        "https://169.254.169.254",
        "https://[::1]",
        "https://[fd00::1]",
        "https://2130706433",
        "https://127.1",
    ],
)
def test_rejects_private_loopback_and_link_local_hosts(base_url):
    with pytest.raises(ValueError):
        validate_provider_base_url(base_url)


def test_ttn_config_fills_lora_defaults():
    config = validate_provider_config(
        "ttn",
        {
            "base_url": "https://eu1.cloud.thethings.network",
            "api_key": "secret",
            "application_id": "app-1",
        },
    )
    assert config["frequency_plan_id"] == "AU_915_928_FSB_2"
    assert config["lorawan_version"] == "1.0.3"
    assert config["lorawan_phy_version"] == "1.0.3-a"


def test_ttn_config_accepts_lora_overrides():
    config = validate_provider_config(
        "ttn",
        {
            "base_url": "https://eu1.cloud.thethings.network",
            "api_key": "secret",
            "application_id": "app-1",
            "frequency_plan_id": "EU_863_870_TTN",
            "lorawan_version": "1.0.2",
            "lorawan_phy_version": "1.0.2-b",
        },
    )
    assert config["frequency_plan_id"] == "EU_863_870_TTN"
    assert config["lorawan_version"] == "1.0.2"
    assert config["lorawan_phy_version"] == "1.0.2-b"


def test_ttn_config_rejects_private_base_url():
    with pytest.raises(ValidationError, match="base_url"):
        validate_provider_config(
            "ttn", _ttn_config("http://169.254.169.254/latest/meta-data")
        )


def test_everynet_config_rejects_private_base_url():
    with pytest.raises(ValidationError, match="base_url"):
        validate_provider_config(
            "everynet", _ttn_config("https://192.168.0.1")
        )
