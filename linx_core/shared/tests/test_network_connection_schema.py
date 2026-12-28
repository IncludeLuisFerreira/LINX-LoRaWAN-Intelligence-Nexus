"""Validação de ``base_url`` de conexões southbound contra SSRF (#376)."""

import socket

import pytest
from pydantic import ValidationError

from linx_shared.schemas import network_connection
from linx_shared.schemas.network_connection import (
    validate_provider_base_url,
    validate_provider_config,
)
from linx_shared.security.egress import (
    resolve_outbound_target as real_resolve_outbound_target,
)


def _addrinfo(*addresses: str):
    return [
        (
            socket.AF_INET6 if ":" in address else socket.AF_INET,
            0,
            0,
            "",
            (address, 443),
        )
        for address in addresses
    ]


@pytest.fixture(autouse=True)
def _dns(monkeypatch):
    def fake_lookup(hostname, *_args):
        if hostname == "rebind.example":
            return _addrinfo("127.0.0.1")
        return _addrinfo("93.184.216.34")

    def fake_resolve(value: str, *, resolver=None):
        return real_resolve_outbound_target(
            value,
            resolver=resolver or fake_lookup,
        )

    monkeypatch.setattr(
        network_connection, "resolve_outbound_target", fake_resolve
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


@pytest.mark.parametrize("provider_type", ["ttn", "everynet"])
def test_provider_config_rejects_hostname_resolving_private(provider_type):
    with pytest.raises(ValidationError, match="base_url"):
        validate_provider_config(
            provider_type, _ttn_config("https://rebind.example/hook")
        )
