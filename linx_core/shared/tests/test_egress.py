"""Testes da política compartilhada de egresso/SSRF (#439)."""

import asyncio
import socket

import pytest

from linx_shared.security.egress import (
    OutboundURLError,
    is_public_ip,
    resolve_outbound_target,
    resolve_outbound_target_async,
    resolve_public_ips,
    validate_outbound_url,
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


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/hook",
        "https://8.8.8.8/hook",
        "https://[2001:4860:4860::8888]/hook",
    ],
)
def test_accepts_public_https_urls(url):
    assert validate_outbound_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "ftp://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://localhost/hook",
        "https://service.localhost/hook",
        "https://metadata.google.internal/hook",
        "https://service.internal/hook",
        "https://127.0.0.1/hook",
        "https://10.0.0.1/hook",
        "https://172.16.0.1/hook",
        "https://192.168.1.1/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/hook",
        "https://[fd00::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://[fe80::1%25eth0]/hook",
        "https://2130706433/hook",
        "https://127.1/hook",
        "https://metadata/hook",
    ],
)
def test_rejects_non_public_or_malformed_urls(url):
    with pytest.raises(OutboundURLError):
        validate_outbound_url(url)


def test_public_ip_check_handles_mapped_and_special_ranges():
    assert is_public_ip("8.8.8.8") is True
    assert is_public_ip("2001:4860:4860::8888") is True
    assert is_public_ip("::ffff:127.0.0.1") is False
    assert is_public_ip("169.254.169.254") is False
    assert is_public_ip("100.64.0.1") is False


def test_resolver_accepts_only_public_addresses():
    result = resolve_public_ips(
        "example.com",
        443,
        resolver=lambda *_args: _addrinfo(
            "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"
        ),
    )
    assert [str(item) for item in result] == [
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    ]


def test_resolver_rejects_any_private_answer():
    with pytest.raises(OutboundURLError, match="resolves to a private"):
        resolve_public_ips(
            "rebind.example",
            443,
            resolver=lambda *_args: _addrinfo("93.184.216.34", "10.0.0.10"),
        )


def test_resolver_rejects_private_ipv6_answer():
    with pytest.raises(OutboundURLError, match="resolves to a private"):
        resolve_public_ips(
            "rebind-v6.example",
            443,
            resolver=lambda *_args: _addrinfo("::1"),
        )


def test_resolve_outbound_target_returns_pinned_data():
    target = resolve_outbound_target(
        "https://example.com/hook",
        resolver=lambda *_args: _addrinfo("93.184.216.34"),
    )
    assert target.hostname == "example.com"
    assert target.port == 443
    assert [str(item) for item in target.addresses] == ["93.184.216.34"]


def test_resolve_outbound_target_async_revalidates_private_answer():
    with pytest.raises(OutboundURLError, match="resolves to a private"):
        asyncio.run(
            resolve_outbound_target_async(
                "https://rebind.example/hook",
                resolver=lambda *_args: _addrinfo("127.0.0.1"),
            )
        )
