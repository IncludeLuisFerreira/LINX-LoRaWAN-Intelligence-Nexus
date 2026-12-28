"""Cliente HTTP de saída com DNS pinado para webhooks (#439).

O backend resolve o hostname de novo a cada nova conexão, recusa qualquer IP
não público e conecta no IP validado. O TLS continua validando o hostname
original via SNI do httpcore.
"""

from __future__ import annotations

from typing import Any

import httpx
from linx_shared.security.egress import resolve_public_ips_async


class PinningAsyncBackend:
    """Envolve o network backend do httpcore e fixa o IP da conexão."""

    def __init__(self, inner: Any, *, resolver=None) -> None:
        self._inner = inner
        self._resolver = resolver

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        addresses = await resolve_public_ips_async(
            host, port, resolver=self._resolver
        )
        last_error: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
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
    """Instala o backend com pinning em um ``httpx.AsyncHTTPTransport``.

    Falha fechado: um transporte sem o pool/backend esperado nunca segue sem
    pinning, pois isso reabriria a janela de DNS rebinding.
    """
    pool = getattr(transport, "_pool", None)
    backend = getattr(pool, "_network_backend", None)
    if pool is None or backend is None:
        raise RuntimeError(
            "cannot install DNS pinning: transport has no network backend"
        )
    pool._network_backend = PinningAsyncBackend(backend, resolver=resolver)
    return transport


def safe_async_client(
    *,
    timeout: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver=None,
) -> httpx.AsyncClient:
    """Cria ``AsyncClient`` sem redirects nem proxy do ambiente."""
    if transport is None:
        transport = install_pinning(
            httpx.AsyncHTTPTransport(trust_env=False),
            resolver=resolver,
        )
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )
