"""Testes do backend síncrono com DNS pinado dos adapters (#439)."""

import socket
from types import SimpleNamespace

import httpx2
import pytest
from linx_shared.security.egress import OutboundURLError

from control_api.providers.egress import (
    PinningSyncBackend,
    install_pinning,
    safe_client,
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

    def connect_tcp(self, host, port, **kwargs):
        self.hosts.append(host)
        return "stream"


def test_pinning_sync_backend_connects_to_validated_ip():
    inner = FakeInnerBackend()
    backend = PinningSyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("93.184.216.34"),
    )

    result = backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["93.184.216.34"]


def test_pinning_sync_backend_rejects_dns_rebinding_to_private():
    inner = FakeInnerBackend()
    backend = PinningSyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("169.254.169.254"),
    )

    with pytest.raises(OutboundURLError, match="private"):
        backend.connect_tcp("rebind.example", 443)

    assert inner.hosts == []


def test_ttn_adapter_rejects_redirect_response():
    from control_api.providers.ttn_adapter import TtnAdapter
    from tests.test_ttn_adapter import connection

    adapter = TtnAdapter(
        client=httpx2.Client(
            transport=httpx2.MockTransport(
                lambda request: httpx2.Response(
                    302,
                    headers={"Location": "http://127.0.0.1/"},
                    request=request,
                )
            )
        )
    )
    from control_api.providers.base import ProviderValidationError

    with pytest.raises(ProviderValidationError, match="status 302"):
        adapter.validate_connection(
            connection(
                {
                    "base_url": "https://eu1.cloud.thethings.network",
                    "api_key": "key",
                    "application_id": "app",
                }
            )
        )


class FailingHostsBackend(FakeInnerBackend):
    def __init__(self, failing: set[str]) -> None:
        super().__init__()
        self._failing = failing

    def connect_tcp(self, host, port, **kwargs):
        if host in self._failing:
            raise OSError(f"connect failed for {host}")
        return super().connect_tcp(host, port, **kwargs)


def test_pinning_sync_backend_connects_to_ipv6():
    inner = FakeInnerBackend()
    backend = PinningSyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo("2001:4860:4860::8888"),
    )

    result = backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["2001:4860:4860::8888"]


def test_pinning_sync_backend_tries_next_validated_address():
    inner = FailingHostsBackend({"93.184.216.34"})
    backend = PinningSyncBackend(
        inner,
        resolver=lambda *_args: _addrinfo(
            "93.184.216.34", "2001:4860:4860::8888"
        ),
    )

    result = backend.connect_tcp("example.com", 443)

    assert result == "stream"
    assert inner.hosts == ["2001:4860:4860::8888"]


def test_install_pinning_wraps_real_transport():
    transport = httpx2.HTTPTransport(trust_env=False)

    result = install_pinning(transport)

    assert result is transport
    assert isinstance(transport._pool._network_backend, PinningSyncBackend)


def test_install_pinning_fails_closed_without_backend():
    with pytest.raises(RuntimeError, match="DNS pinning"):
        install_pinning(object())

    with pytest.raises(RuntimeError, match="DNS pinning"):
        install_pinning(SimpleNamespace(_pool=object()))


def test_safe_client_sets_pinning_and_no_redirects():
    with safe_client(timeout=5.0) as client:
        assert client.follow_redirects is False
        assert isinstance(
            client._transport._pool._network_backend, PinningSyncBackend
        )
