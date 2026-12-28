"""Testes do cliente de egresso com DNS pinado (#439)."""

import socket

import pytest
from linx_shared.security.egress import OutboundURLError

from telemetry_edge.egress import PinningAsyncBackend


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
