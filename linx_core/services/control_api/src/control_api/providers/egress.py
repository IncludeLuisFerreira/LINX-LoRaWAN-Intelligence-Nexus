"""Cliente HTTP de saída dos adapters com DNS pinado (#439)."""

from __future__ import annotations

from typing import Any

import httpx2
from linx_shared.security.egress import resolve_public_ips


class PinningSyncBackend:
    """Resolve e valida o destino antes de abrir a conexão TCP."""

    def __init__(self, inner: Any, *, resolver=None) -> None:
        self._inner = inner
        self._resolver = resolver

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        addresses = resolve_public_ips(host, port, resolver=self._resolver)
        last_error: Exception | None = None
        for address in addresses:
            try:
                return self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        assert last_error is not None
        raise last_error

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def install_pinning(transport: Any, *, resolver=None) -> Any:
    """Instala o pinning no transporte; falha fechado sem backend esperado."""
    pool = getattr(transport, "_pool", None)
    backend = getattr(pool, "_network_backend", None)
    if pool is None or backend is None:
        raise RuntimeError(
            "cannot install DNS pinning: transport has no network backend"
        )
    pool._network_backend = PinningSyncBackend(backend, resolver=resolver)
    return transport


def safe_client(*, timeout: float, resolver=None) -> httpx2.Client:
    """Cliente síncrono sem redirects/proxies do ambiente e com IP pinado."""
    transport = install_pinning(
        httpx2.HTTPTransport(trust_env=False), resolver=resolver
    )
    return httpx2.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )
