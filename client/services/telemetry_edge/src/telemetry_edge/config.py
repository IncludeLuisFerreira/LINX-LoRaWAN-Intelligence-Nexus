"""Configuração do telemetry_edge do tenant.

Cada stack do `client/` representa uma aplicação (`APP_ID`) com o seu próprio
TimescaleDB local. O edge lê somente esse banco; não há dependência de banco
central.
"""

from __future__ import annotations

from urllib.parse import quote_plus

from linx_shared.messaging.events import canonical_exchange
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


def _require_url(env_var: str, value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(
            f"{env_var} is required and must not be empty; set it in the "
            "environment before starting the service."
        )
    lowered = cleaned.lower()
    if "guest:guest" in lowered:
        raise ValueError(
            f"{env_var} uses the insecure default credential "
            "'guest:guest'; set unique credentials in the environment "
            "before starting."
        )
    if "changeme" in lowered or "change-me" in lowered:
        raise ValueError(
            f"{env_var} contains a placeholder credential; set a real "
            "connection string in the environment before starting."
        )
    return cleaned


class ConsumerSettings(BaseSettings):
    app_id: str = ""
    # Contexto confiável para a dimensão TenantId (nunca vem de payload/query).
    tenant_id: str = ""
    rabbit_url: str = Field(default="", repr=False)
    rabbit_prefetch_count: int = 50
    consumer_handler_timeout_seconds: float = 30.0
    ext_redis_url: str = "redis://localhost:6379/0"
    db_host: str = "timescaledb"
    db_port: int = 5432
    db_user: str = "tenant"
    db_password: str = Field(default="", repr=False)
    db_name: str = "tenantdb"
    store_schema: str = "public"
    store_min_size: int = 1
    store_max_size: int = 10
    app_service_token: str = Field(default="", repr=False)
    control_api_url: str = "http://control_api:8000"
    # Sync da credencial de leitura do endpoint externo (política do cache).
    telemetry_credential_ttl_seconds: float = 30.0
    telemetry_credential_retry_seconds: float = 1.0
    stream_ticket_secret: str = Field(default="", repr=False)
    stream_ticket_ttl_seconds: int = 60
    stream_heartbeat_seconds: float = 20.0
    stream_resume_limit: int = 50
    # Stream durável em Redis Streams (#447). O store local é a fonte de
    # verdade; o stream é um buffer curto com retenção explícita.
    stream_block_ms: int = Field(default=1000, ge=1)
    stream_max_connections: int = Field(default=100, ge=1)
    stream_maxlen: int = Field(default=1000, ge=1)
    stream_backfill_max_pages: int = Field(default=20, ge=1)
    stream_backfill_timeout_seconds: float = Field(default=10.0, gt=0)
    stream_buffer_limit: int = Field(default=1000, ge=1)
    # Webhooks persistidos no TimescaleDB local do tenant. A DSN deriva de
    # store_dsn.
    webhook_http_timeout_seconds: float = 10.0
    webhook_worker_poll_seconds: float = 1.0
    webhook_worker_batch_size: int = 50
    webhook_retry_poll_seconds: float = 1.0
    webhook_retry_batch_size: int = 50
    webhook_queue_max_length: int = 1000
    webhook_dlq_max_length: int = 1000
    webhook_queue_max_age_seconds: float = 86400.0
    webhook_lease_ttl_seconds: float = 30.0
    webhook_consumer_ttl_seconds: float = 30.0
    webhook_reaper_poll_seconds: float = 1.0
    webhook_replay_max_per_window: int = 100
    webhook_replay_window_seconds: float = 3600.0
    # Retenção/compressão (#449). O plano vem de Tenant.tags["plan"] via
    # provisionamento (env TENANT_PLAN) e sync periódico com o control_api;
    # ausente/desconhecido usa os defaults conservadores abaixo.
    tenant_plan: str = ""
    retention_policy_sync_enabled: bool = True
    retention_policy_sync_interval_seconds: float = 60.0
    retention_policy_sync_timeout_seconds: float = 5.0
    retention_default_telemetry_days: int = 30
    retention_default_compression_days: int = 7
    retention_default_webhook_delivery_days: int = 7
    webhook_purge_enabled: bool = True
    webhook_purge_interval_seconds: float = 3600.0
    webhook_purge_batch_size: int = 500
    webhook_secret_kms_key_id: str = ""
    webhook_secret_allow_local_fallback: bool = False
    linx_encryption_key: str = Field(default="", repr=False)
    webhook_secret_rotation_window_seconds: int = 86400
    webhook_signature_tolerance_seconds: int = 300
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

    @field_validator("rabbit_url")
    @classmethod
    def _validate_rabbit_url(cls, value: str) -> str:
        return _require_url("RABBIT_URL", value)

    @field_validator("db_password")
    @classmethod
    def _validate_db_password(cls, value: str) -> str:
        return _require_secret("DB_PASSWORD", value)

    @property
    def edge_queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.edge"

    @property
    def rabbit_exchange(self) -> str:
        return f"linx.telemetry.{self.app_id}"

    @property
    def edge_binding_key(self) -> str:
        return f"application.{self.app_id}.#"

    @property
    def canonical_exchange(self) -> str:
        return canonical_exchange(self.app_id)

    @property
    def canonical_binding_key(self) -> str:
        return f"tenant.{self.app_id}.canonical"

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
