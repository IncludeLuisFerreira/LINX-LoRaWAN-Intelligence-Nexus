"""Schemas de conexão southbound e validação de configuração por provedor."""

from __future__ import annotations

import ipaddress
import socket
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from linx_shared.core.uuid4 import UUID4

ProviderType = Literal["chirpstack", "ttn", "everynet", "generic_ingest"]

# Hosts locais/metadata nunca podem ser alvo de requisição server-side feita
# com um ``base_url`` controlado pelo tenant (proteção contra SSRF).
BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
    }
)


def validate_provider_base_url(value: str) -> str:
    """Valida ``base_url`` de provedor contra SSRF e transporte inseguro.

    Exige HTTPS e rejeita hosts locais, IPs não globais (privados, loopback,
    link-local como ``169.254.169.254``) e formas numéricas/hexadecimais que
    resolvem para endereços internos.
    """
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError("base_url must not be empty")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError("base_url must use https")
    if parsed.username or parsed.password:
        raise ValueError("base_url must not include userinfo")
    if not parsed.hostname:
        raise ValueError("base_url must include a host")

    hostname = parsed.hostname.rstrip(".").lower()
    if not hostname:
        raise ValueError("base_url must include a host")
    if "%" in hostname:
        raise ValueError("base_url host must not include a zone id")
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(".localhost"):
        raise ValueError("base_url host is not allowed")

    address: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        # Formas curtas/inteiras de IPv4 (ex.: ``2130706433``, ``127.1``)
        # também são aceitas por resolvedores e não são cobertas por
        # ``ipaddress``.
        try:
            address = ipaddress.ip_address(socket.inet_aton(hostname))
        except OSError:
            address = None
    if address is not None and not address.is_global:
        raise ValueError(
            "base_url must not target private, loopback or link-local hosts"
        )

    return cleaned


# Partes do nome de uma chave de config cujo valor nunca deve ser devolvido.
SENSITIVE_KEY_PARTS = (
    "token",
    "key",
    "secret",
    "password",
    "passwd",
)


class NetworkConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    provider_type: ProviderType
    config: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class NetworkConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    tenant_id: UUID4
    app_id: UUID4
    name: str
    provider_type: str
    status: str
    is_default: bool
    created_at: datetime
    config: dict[str, Any] = Field(default_factory=dict)
    ingest_token: str | None = None

    @classmethod
    def from_connection(
        cls,
        connection: Any,
        *,
        config: dict[str, Any] | None = None,
        ingest_token: str | None = None,
    ) -> "NetworkConnectionResponse":
        return cls(
            id=connection.id,
            tenant_id=connection.tenant_id,
            app_id=connection.app_id,
            name=connection.name,
            provider_type=connection.provider_type,
            status=connection.status,
            is_default=connection.is_default,
            created_at=connection.created_at,
            config=mask_config(config or {}),
            ingest_token=ingest_token,
        )


def mask_config(config: dict[str, Any]) -> dict[str, Any]:
    """Mascara valores de chaves sensíveis, preservando o restante."""
    masked: dict[str, Any] = {}
    for key, value in config.items():
        lowered = str(key).lower()
        if any(part in lowered for part in SENSITIVE_KEY_PARTS):
            masked[key] = "***"
        else:
            masked[key] = value
    return masked


class ChirpStackConnectionConfig(BaseModel):
    """ChirpStack interno usa as settings do serviço; config é opcional."""

    model_config = ConfigDict(extra="allow")


class TtnConnectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1)
    api_key: str = Field(min_length=1)
    application_id: str = Field(min_length=1)
    frequency_plan_id: str = Field(default="AU_915_928_FSB_2", min_length=1)
    lorawan_version: str = Field(default="1.0.3", min_length=1)
    lorawan_phy_version: str = Field(default="1.0.3-a", min_length=1)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return validate_provider_base_url(value)


class EverynetConnectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1)
    api_key: str = Field(min_length=1)
    application_id: str = Field(min_length=1)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return validate_provider_base_url(value)


class GenericIngestConfig(BaseModel):
    model_config = ConfigDict(extra="allow")


CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "chirpstack": ChirpStackConnectionConfig,
    "ttn": TtnConnectionConfig,
    "everynet": EverynetConnectionConfig,
    "generic_ingest": GenericIngestConfig,
}


def validate_provider_config(
    provider_type: str, config: dict[str, Any]
) -> dict[str, Any]:
    """Valida e normaliza ``config`` conforme o ``provider_type``."""
    model = CONFIG_MODELS.get(provider_type)
    if model is None:
        raise ValueError(f"unsupported provider_type: {provider_type}")
    return model.model_validate(config or {}).model_dump()
