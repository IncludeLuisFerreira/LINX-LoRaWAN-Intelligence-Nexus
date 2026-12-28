"""Validação de URLs e destinos de egresso contra SSRF (#439).

A validação estática serve para criação/atualização de configurações; a
resolução de DNS + validação dos IPs é usada no momento da conexão para evitar
DNS rebinding. Nenhum resolvedor deve aceitar endereços não globais.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
    }
)
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")


class OutboundURLError(ValueError):
    """URL ou destino de rede recusado pela política de egresso."""


@dataclass(frozen=True)
class ResolvedOutboundTarget:
    url: str
    hostname: str
    port: int
    addresses: tuple[IPAddress, ...]


def is_public_ip(value: str | IPAddress) -> bool:
    """True apenas para IPs roteáveis publicamente."""
    try:
        address = (
            value
            if isinstance(
                value, (ipaddress.IPv4Address, ipaddress.IPv6Address)
            )
            else ipaddress.ip_address(str(value))
        )
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


def _parse_host_ip(hostname: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(hostname))
    except OSError:
        return None


def validate_outbound_url(value: str) -> str:
    """Valida sintaticamente uma URL HTTPS de egresso controlado por tenant."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise OutboundURLError("url must not be empty")
    if len(cleaned) > 2048:
        raise OutboundURLError("url is too long")

    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise OutboundURLError("url has an invalid port") from exc
    if parsed.scheme.lower() != "https":
        raise OutboundURLError("url must use https")
    if parsed.username or parsed.password:
        raise OutboundURLError("url must not include userinfo")
    if not parsed.hostname:
        raise OutboundURLError("url must include a host")
    if port is not None and not 1 <= port <= 65535:
        raise OutboundURLError("url has an invalid port")

    hostname = parsed.hostname.rstrip(".").lower()
    if not hostname:
        raise OutboundURLError("url must include a host")
    if "%" in hostname:
        raise OutboundURLError("url host must not include a zone id")
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_SUFFIXES):
        raise OutboundURLError("url host is not allowed")

    address = _parse_host_ip(hostname)
    if address is not None:
        if not is_public_ip(address):
            raise OutboundURLError(
                "url must not target private, loopback or link-local hosts"
            )
        return cleaned

    if "." not in hostname:
        raise OutboundURLError("url host must be a public hostname")
    return cleaned


def _infos_to_addresses(
    infos: Iterable[tuple],
) -> tuple[IPAddress, ...]:
    addresses: list[IPAddress] = []
    for info in infos:
        if len(info) < 5:
            continue
        family = info[0]
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        sockaddr = info[4]
        raw = sockaddr[0] if sockaddr else ""
        try:
            address = ipaddress.ip_address(str(raw))
        except ValueError:
            continue
        if not is_public_ip(address):
            raise OutboundURLError(
                "url host resolves to a private, loopback or "
                "link-local address"
            )
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise OutboundURLError("url host did not resolve to a public address")
    return tuple(addresses)


def resolve_public_ips(
    hostname: str,
    port: int,
    *,
    resolver=None,
) -> tuple[IPAddress, ...]:
    """Resolve o host e exige que todos os IPs sejam públicos."""
    lookup = resolver or socket.getaddrinfo
    try:
        infos = lookup(hostname, port, 0, socket.SOCK_STREAM)
    except OSError as exc:
        raise OutboundURLError("url host could not be resolved") from exc
    return _infos_to_addresses(infos)


async def resolve_public_ips_async(
    hostname: str,
    port: int,
    *,
    resolver=None,
) -> tuple[IPAddress, ...]:
    """Versão assíncrona de :func:`resolve_public_ips`."""
    if resolver is not None:
        infos = await asyncio.to_thread(
            resolver, hostname, port, 0, socket.SOCK_STREAM
        )
        return _infos_to_addresses(infos)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OutboundURLError("url host could not be resolved") from exc
    return _infos_to_addresses(infos)


def resolve_outbound_target(
    value: str,
    *,
    resolver=None,
) -> ResolvedOutboundTarget:
    """Valida URL estática e resolve os IPs públicos do host."""
    cleaned = validate_outbound_url(value)
    parsed = urlsplit(cleaned)
    hostname = (parsed.hostname or "").rstrip(".").lower()
    port = parsed.port or 443
    addresses = resolve_public_ips(hostname, port, resolver=resolver)
    return ResolvedOutboundTarget(
        url=cleaned,
        hostname=hostname,
        port=port,
        addresses=addresses,
    )


async def resolve_outbound_target_async(
    value: str,
    *,
    resolver=None,
) -> ResolvedOutboundTarget:
    """Versão assíncrona de :func:`resolve_outbound_target`."""
    cleaned = validate_outbound_url(value)
    parsed = urlsplit(cleaned)
    hostname = (parsed.hostname or "").rstrip(".").lower()
    port = parsed.port or 443
    addresses = await resolve_public_ips_async(
        hostname, port, resolver=resolver
    )
    return ResolvedOutboundTarget(
        url=cleaned,
        hostname=hostname,
        port=port,
        addresses=addresses,
    )
