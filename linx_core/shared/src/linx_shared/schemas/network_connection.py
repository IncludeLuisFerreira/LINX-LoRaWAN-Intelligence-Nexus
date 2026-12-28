"""Schemas de conexão southbound e validação de configuração por provedor."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from linx_shared.core.uuid4 import UUID4
from linx_shared.security.egress import (
    OutboundURLError,
    resolve_outbound_target,
)

ProviderType = Literal["chirpstack", "ttn", "everynet", "generic_ingest"]


def validate_provider_base_url(value: str, *, resolver=None) -> str:
    """Valida ``base_url`` de provedor contra SSRF e DNS não público."""
    try:
        return resolve_outbound_target(value, resolver=resolver).url
    except OutboundURLError as exc:
        message = str(exc).replace("url", "base_url")
        raise ValueError(message) from exc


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
