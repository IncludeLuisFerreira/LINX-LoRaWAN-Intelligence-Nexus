"""Testes do cliente de egresso com DNS pinado (#439)."""

import socket
from types import SimpleNamespace

import httpx
import pytest
from linx_shared.security.egress import OutboundURLError

from telemetry_edge.egress import (
    PinningAsyncBackend,
    install_pinning,
    safe_async_client,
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


class FakeInnerBackend:
    def __init__(self) -> None:
        self.hosts: list[str] = []

    async def connect_tcp(self, host, port, **kwargs):
        self.hosts.append(host)
        return "stream"


async def test_pinning_backend_connects_to_validated_ip():
    inner = FakeInnerBackend()
    backend = PinningAsyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("93.184.216.34"),
    )

    result = await backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["93.184.216.34"]


async def test_pinning_backend_rejects_dns_rebinding_to_private():
    inner = FakeInnerBackend()
    backend = PinningAsyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("127.0.0.1"),
    )

    with pytest.raises(OutboundURLError, match="private"):
        await backend.connect_tcp("rebind.example", 443)

    assert inner.hosts == []


class FailingHostsBackend(FakeInnerBackend):
    def __init__(self, failing: set[str]) -> None:
        super().__init__()
        self._failing = failing

    async def connect_tcp(self, host, port, **kwargs):
        if host in self._failing:
            raise OSError(f"connect failed for {host}")
        return await super().connect_tcp(host, port, **kwargs)


async def test_pinning_backend_connects_to_ipv6():
    inner = FakeInnerBackend()
    backend = PinningAsyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("2001:4860:4860::8888"),
    )

    result = await backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["2001:4860:4860::8888"]


async def test_pinning_backend_tries_next_validated_address():
    inner = FailingHostsBackend({"93.184.216.34"})
    backend = PinningAsyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo(
            "93.184.216.34", "2001:4860:4860::8888"
        ),
    )

    result = await backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["2001:4860:4860::8888"]


async def test_pinning_backend_raises_when_all_addresses_fail():
    inner = FailingHostsBackend({"93.184.216.34", "2001:4860:4860::8888"})
    backend = PinningAsyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo(
            "93.184.216.34", "2001:4860:4860::8888"
        ),
    )

    with pytest.raises(OSError):
        await backend.connect_tcp("example.com", 443)


def test_install_pinning_wraps_real_transport():
    transport = httpx.AsyncHTTPTransport(trust_env=False)

    result = install_pinning(transport)

    assert result is transport
    assert isinstance(transport._pool._network_backend, PinningAsyncBackend)


def test_install_pinning_fails_closed_without_backend():
    with pytest.raises(RuntimeError, match="DNS pinning"):
        install_pinning(object())

    with pytest.raises(RuntimeError, match="DNS pinning"):
        install_pinning(SimpleNamespace(_pool=object()))


async def test_safe_async_client_sets_pinning_and_no_redirects():
    client = safe_async_client()
    try:
        assert client.follow_redirects is False
        assert isinstance(
            client._transport._pool._network_backend,
            PinningAsyncBackend,
        )
    finally:
        await client.aclose()


async def test_safe_async_client_does_not_follow_redirect():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://169.254.169.254/latest/meta-data"},
            request=request,
        )

    client = safe_async_client(transport=httpx.MockTransport(handler))
    try:
        response = await client.get("https://example.com/hook")
    finally:
        await client.aclose()

    assert response.status_code == 302
    assert len(seen) == 1
