"""Configuração do telemetry_edge do tenant.

Cada stack do `client/` representa uma aplicação (`APP_ID`) com o seu próprio
TimescaleDB local. O edge lê somente esse banco; não há dependência de banco
central.
"""

from __future__ import annotations

from urllib.parse import quote_plus

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = frozenset(
    {
        "changeme",
        "change-me",
        "change-me-in-production",
        "replace-me",
        "replace_me",
        "password",
        "secret",
        "todo",
    }
)


def _require_secret(env_var: str, value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(
            f"{env_var} is required and must not be empty; set it in the "
            "environment before starting the service."
        )
    if cleaned.lower() in _PLACEHOLDER_SECRETS:
        raise ValueError(
            f"{env_var} uses the forbidden placeholder value {cleaned!r}; "
            "set a unique secret in the environment before starting."
        )
    return cleaned


class ConsumerSettings(BaseSettings):
    app_id: str = ""
    db_host: str = "timescaledb"
    db_port: int = 5432
    db_user: str = "tenant"
    db_password: str = Field(default="", repr=False)
    db_name: str = "tenantdb"
    store_schema: str = "public"
    store_min_size: int = 1
    store_max_size: int = 10
    edge_service_token: str = Field(default="", repr=False)
    control_api_url: str = "http://control_api:8000"
    stream_ticket_secret: str = Field(default="", repr=False)
    stream_ticket_ttl_seconds: int = 60
    stream_heartbeat_seconds: float = 20.0
    stream_resume_limit: int = 50
    http_host: str = "0.0.0.0"
    http_port: int = 8000

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError(
                "APP_ID is required and must not be empty; each tenant edge "
                "serves exactly one application."
            )
        return cleaned

    @field_validator("db_password")
    @classmethod
    def _validate_db_password(cls, value: str) -> str:
        return _require_secret("DB_PASSWORD", value)

    @property
    def store_dsn(self) -> str:
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        return (
            f"postgresql://{user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )


# Compatibilidade com o padrão do serviço central (`Settings`).
Settings = ConsumerSettings

settings = ConsumerSettings()
