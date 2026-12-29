import secrets
import uuid
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException, status
from linx_shared.core.config import (
    Settings,
    require_connection_string,
    require_secret,
)
from linx_shared.crypto import (
    APP_KEY_ENCRYPTION_KEY_ENV,
    AppKeyCryptoError,
    load_app_key_encryption_key,
)
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.security.credential_rotation import (
    CREDENTIAL_APP_SERVICE_TOKEN,
    CREDENTIAL_MQTT,
    CREDENTIAL_RABBITMQ,
    parse_secret_keyring,
    resolve_keyring_secret,
)
from pydantic import (
    AliasChoices,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


def parse_gateway_ops_tenant_allowlist(raw: str | None) -> frozenset[UUID]:
    """Parseia CSV de UUIDs de tenants autorizados para a frota de gateways.

    Espaços são aparados e entradas vazias ignoradas. Qualquer UUID malformado
    levanta ``ValueError`` (erro de startup). Lista vazia resulta em conjunto
    vazio, que a autorização trata como fail-closed para JWT não-admin.
    """
    tenants: set[UUID] = set()
    for item in (raw or "").split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            tenants.add(UUID(cleaned))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError(
                "GATEWAY_FLEET_TENANT_IDS contains an invalid UUID: "
                f"{cleaned!r}"
            ) from exc
    return frozenset(tenants)


class ControleSettings(Settings):
    environment: Literal["development", "staging", "production"] = (
        "development"
    )
    jwt_public_key: str = Field(default="", repr=False)
    tenant_agent_grpc_target: str = ""
    tenant_agent_grpc_port: int = 50053
    tenant_agent_grpc_timeout_seconds: float = 5.0
    tenant_agent_grpc_allow_insecure: bool = False
    app_service_token_pepper: str = Field(default="", repr=False)
    app_service_token_secrets: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices(
            "APP_SERVICE_TOKEN_SECRETS",
            "APP_SERVICE_TOKEN_PEPPERS",
            "app_service_token_secrets",
        ),
    )
    credential_rotation_grace_seconds: float = 3600.0
    chirpstack_host: str = "localhost:8080"
    chirpstack_api_token: str = Field(default="", repr=False)
    chirpstack_use_tls: bool = True
    chirpstack_ca_cert: str | None = None
    app_key_encryption_key: str = Field(default="", repr=False)
    rabbitmq_management_url: str = "http://rabbitmq:15672"
    rabbitmq_admin_user: str = "linx"
    rabbitmq_admin_password: str = Field(default="", repr=False)
    rabbitmq_vhost: str = "/"
    aws_region: str = "us-east-2"
    cloudwatch_endpoint_url: str = ""
    rabbitmq_tenant_secret: str = Field(default="", repr=False)
    rabbitmq_tenant_secrets: str = Field(default="", repr=False)
    rabbitmq_amqp_host: str = "rabbitmq:5672"
    rabbitmq_amqp_url: str = Field(default="", repr=False)
    job_max_attempts: int = 3
    provisioner_grpc_host: str = ""
    provisioner_grpc_timeout_seconds: float = 10.0
    provisioner_grpc_ca_cert_path: str = ""
    provisioner_grpc_client_cert_path: str = ""
    provisioner_grpc_client_key_path: str = ""
    provisioner_grpc_allow_insecure: bool = False
    rule_sync_worker_enabled: bool = True
    rule_sync_interval_seconds: float = 30.0
    rule_sync_max_attempts: int = 5
    rule_sync_backoff_seconds: float = 10.0
    rule_sync_backoff_max_seconds: float = 3600.0
    rule_sync_claim_ttl_seconds: float = 30.0
    downlink_worker_enabled: bool = True
    downlink_worker_interval_seconds: float = 30.0
    downlink_max_attempts: int = 3
    downlink_max_queue_size: int = 1000
    downlink_backoff_seconds: float = 2.0
    downlink_backoff_max_seconds: float = 30.0
    downlink_claim_ttl_seconds: float = 30.0
    downlink_retention_seconds: float = 604800.0
    audit_log_retention_days: int = 365
    tenant_health_monitor_enabled: bool = False
    tenant_health_monitor_interval_seconds: float = 10.0
    tenant_health_monitor_timeout_seconds: float = 5.0
    tenant_health_monitor_down_threshold_seconds: float = 60.0
    tenant_health_monitor_host: str = "127.0.0.1"
    observability_queue_sampling_enabled: bool = True
    observability_queue_sampling_interval_seconds: float = 60.0
    grpc_enabled: bool = True
    grpc_host: str = "0.0.0.0"
    grpc_port: int = 50051
    grpc_ca_cert_path: str = ""
    grpc_cert_chain_path: str = ""
    grpc_private_key_path: str = ""
    agent_report_token: str = Field(default="", repr=False)
    notifications_api_url: str = ""
    notifications_service_token: str = Field(default="", repr=False)
    notifications_timeout_seconds: float = 10.0
    telemetry_consumer_url: str = ""
    telemetry_service_token: str = Field(default="", repr=False)
    telemetry_timeout_seconds: float = 10.0
    mosquitto_admin_host: str = ""
    mosquitto_admin_port: int = 8883
    mosquitto_admin_username: str = "linx-admin"
    mosquitto_admin_password: str = Field(default="", repr=False)
    mosquitto_admin_use_tls: bool = True
    mosquitto_admin_ca_cert: str | None = None
    mosquitto_admin_timeout_seconds: float = 5.0
    mosquitto_tenant_secret: str = Field(default="", repr=False)
    mosquitto_tenant_secrets: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices(
            "MOSQUITTO_TENANT_SECRETS",
            "MQTT_TENANT_SECRETS",
            "mosquitto_tenant_secrets",
        ),
    )
    linx_key_pepper: str = Field(repr=False)
    linx_encryption_key: str = Field(repr=False)
    edge_service_token: str = Field(repr=False)
    ext_redis_url: str = "redis://redis:6379/2"
    # Estado de auth (versões/denylist) compartilhado com o identity_api.
    # Precisa apontar para o MESMO Redis/DB do REDIS_URL do identity (DB 1);
    # o EXT_REDIS_URL (DB 2) permanece só cache/rate-limit da API externa.
    auth_redis_url: str = Field(default="redis://localhost:6379/1", repr=False)
    ext_cache_ttl_seconds: int = 30
    ext_api_rate_limit_default: str = "60/minute"
    ext_rate_limit_fail_open: bool = False
    # Fail-closed para checagem de revogação/versão via Redis (#446).
    ext_auth_revocation_fail_open: bool = False
    # Template determinístico do telemetry_edge por aplicação. Cada stack do
    # client/ sobe o serviço com alias DNS `telemetry-edge-<APP_ID>`.
    telemetry_edge_url_template: str = "http://telemetry-edge-{app_id}:8000"
    # CSV de tenants autorizados a operar a frota compartilhada via JWT
    # não-admin com TenantUser.is_gateway_admin. Vazio = fail-closed.
    # Alias principal: GATEWAY_FLEET_TENANT_IDS; os nomes GATEWAY_OPS_*
    # permanecem aceitos por compatibilidade.
    gateway_ops_tenant_allowlist: str = Field(
        default="",
        validation_alias=AliasChoices(
            "GATEWAY_FLEET_TENANT_IDS",
            "GATEWAY_OPS_TENANT_ALLOWLIST",
            "GATEWAY_OPS_ALLOWED_TENANT_IDS",
            "GATEWAY_OPS_TENANT_IDS",
            "OPS_TENANT_ALLOWLIST",
            "gateway_ops_tenant_allowlist",
        ),
    )

    @field_validator("auth_redis_url")
    @classmethod
    def _validate_auth_redis_url(cls, value: str) -> str:
        cleaned = (value or "").strip()
        try:
            parsed = urlparse(cleaned)
            port = parsed.port
        except ValueError as exc:
            raise ValueError(
                "AUTH_REDIS_URL must include a numeric port between "
                "1 and 65535."
            ) from exc
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise ValueError(
                "AUTH_REDIS_URL must be a redis:// or rediss:// URL with "
                "host and port."
            )
        if port is None or not 1 <= port <= 65535:
            raise ValueError(
                "AUTH_REDIS_URL must include an explicit numeric port "
                "between 1 and 65535."
            )
        if parsed.path != "/1":
            raise ValueError(
                "AUTH_REDIS_URL must point to database 1 (path '/1'), "
                "same DB as identity_api REDIS_URL."
            )
        return cleaned

    @field_validator("environment", mode="before")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"development", "staging", "production"}:
            raise ValueError(
                "ENVIRONMENT must be development, staging or production."
            )
        return normalized

    @field_validator("jwt_public_key")
    @classmethod
    def _validate_jwt_public_key(cls, value: str) -> str:
        normalized = value.replace("\\n", "\n").strip()
        normalized = require_secret("JWT_PUBLIC_KEY", normalized)
        try:
            key = serialization.load_pem_public_key(normalized.encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "JWT_PUBLIC_KEY must be a valid PEM public key."
            ) from exc
        if not isinstance(key, rsa.RSAPublicKey):
            raise ValueError("JWT_PUBLIC_KEY must be an RSA public key.")
        if key.key_size < 2048:
            raise ValueError("JWT_PUBLIC_KEY must be at least 2048 bits.")
        return normalized

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        return require_connection_string("DATABASE_URL", value, ("linx:linx",))

    @field_validator("chirpstack_api_token")
    @classmethod
    def _validate_chirpstack_api_token(cls, value: str) -> str:
        return require_secret("CHIRPSTACK_API_TOKEN", value)

    @field_validator("linx_key_pepper")
    @classmethod
    def _validate_linx_key_pepper(cls, value: str) -> str:
        return require_secret("LINX_KEY_PEPPER", value)

    @field_validator("linx_encryption_key")
    @classmethod
    def _validate_linx_encryption_key(cls, value: str) -> str:
        return require_secret("LINX_ENCRYPTION_KEY", value, min_length=32)

    @field_validator("mosquitto_admin_ca_cert", mode="before")
    @classmethod
    def _normalize_mosquitto_admin_ca_cert(cls, value: object) -> str | None:
        # String vazia (default do Compose/env) significa "usar as CAs do
        # sistema". Normaliza para None para nunca chamar tls_set com "".
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("app_key_encryption_key", mode="before")
    @classmethod
    def _validate_app_key_encryption_key(cls, value: object) -> str:
        raw = value if isinstance(value, str) else ""
        normalized = require_secret(APP_KEY_ENCRYPTION_KEY_ENV, raw)
        try:
            load_app_key_encryption_key(normalized)
        except AppKeyCryptoError as exc:
            raise ValueError(
                f"{APP_KEY_ENCRYPTION_KEY_ENV} is invalid: {exc}"
            ) from exc
        return normalized

    @property
    def app_key_encryption_key_bytes(self) -> bytes:
        return load_app_key_encryption_key(self.app_key_encryption_key)

    @field_validator("rabbitmq_admin_password")
    @classmethod
    def _validate_rabbitmq_admin_password(cls, value: str) -> str:
        return require_secret("RABBITMQ_ADMIN_PASSWORD", value)

    @field_validator("rabbitmq_tenant_secret")
    @classmethod
    def _validate_rabbitmq_tenant_secret(cls, value: str) -> str:
        return require_secret("RABBITMQ_TENANT_SECRET", value)

    @field_validator(
        "rabbitmq_tenant_secrets",
        "mosquitto_tenant_secrets",
        "app_service_token_secrets",
    )
    @classmethod
    def _validate_secret_keyrings(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if cleaned:
            parse_secret_keyring(cleaned)
        return cleaned

    @field_validator("job_max_attempts")
    @classmethod
    def _validate_job_max_attempts(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("JOB_MAX_ATTEMPTS deve ser maior que zero")
        return value

    @field_validator("provisioner_grpc_timeout_seconds")
    @classmethod
    def _validate_provisioner_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(
                "PROVISIONER_GRPC_TIMEOUT_SECONDS deve ser maior que zero"
            )
        return value

    @model_validator(mode="after")
    def _validate_provisioner_service_token(self) -> "ControleSettings":
        if self.provisioner_grpc_host:
            self.provisioner_service_token = require_secret(
                "PROVISIONER_SERVICE_TOKEN",
                self.provisioner_service_token,
                min_length=32,
            )
        return self

    @model_validator(mode="after")
    def _validate_provisioner_grpc_tls(self) -> "ControleSettings":
        if (
            self.environment == "production"
            and self.provisioner_grpc_allow_insecure
        ):
            raise ValueError(
                "PROVISIONER_GRPC_ALLOW_INSECURE não é permitido em "
                "produção."
            )
        return self

    @model_validator(mode="after")
    def _validate_edge_service_token(self) -> "ControleSettings":
        token = require_secret("EDGE_SERVICE_TOKEN", self.edge_service_token)
        others = {
            "SERVICE_TOKEN": self.service_token,
            "PROVISIONER_SERVICE_TOKEN": self.provisioner_service_token,
            "APP_SERVICE_TOKEN_PEPPER": self.app_service_token_pepper,
            "AGENT_REPORT_TOKEN": self.agent_report_token,
            "NOTIFICATIONS_SERVICE_TOKEN": self.notifications_service_token,
        }
        for name, value in others.items():
            cleaned = (value or "").strip()
            if cleaned and secrets.compare_digest(
                token.encode("utf-8"), cleaned.encode("utf-8")
            ):
                raise ValueError(
                    f"EDGE_SERVICE_TOKEN must differ from {name}."
                )
        self.edge_service_token = token
        return self

    @model_validator(mode="after")
    def _validate_mosquitto_admin(self) -> "ControleSettings":
        if self.mosquitto_admin_host:
            self.mosquitto_admin_password = require_secret(
                "MOSQUITTO_ADMIN_PASSWORD",
                self.mosquitto_admin_password,
                min_length=16,
            )
            self.mosquitto_tenant_secret = require_secret(
                "MOSQUITTO_TENANT_SECRET",
                self.mosquitto_tenant_secret,
                min_length=16,
            )
        return self

    @field_validator("chirpstack_use_tls")
    @classmethod
    def _validate_chirpstack_tls(
        cls, value: bool, info: ValidationInfo
    ) -> bool:
        environment = str(info.data.get("environment", "")).strip().lower()
        if environment == "production" and not value:
            raise ValueError(
                "CHIRPSTACK_USE_TLS must be true in production; "
                "configure the ChirpStack CA certificate and use TLS."
            )
        return value

    @field_validator(
        "rule_sync_interval_seconds",
        "tenant_agent_grpc_timeout_seconds",
        "rule_sync_backoff_seconds",
        "rule_sync_backoff_max_seconds",
        "rule_sync_claim_ttl_seconds",
        "downlink_worker_interval_seconds",
        "downlink_backoff_seconds",
        "downlink_backoff_max_seconds",
        "downlink_claim_ttl_seconds",
        "downlink_retention_seconds",
        "tenant_health_monitor_interval_seconds",
        "tenant_health_monitor_timeout_seconds",
        "tenant_health_monitor_down_threshold_seconds",
        "observability_queue_sampling_interval_seconds",
        "notifications_timeout_seconds",
        "mosquitto_admin_timeout_seconds",
        "credential_rotation_grace_seconds",
    )
    @classmethod
    def _validate_positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("value must be greater than zero")
        return value

    @field_validator("notifications_api_url")
    @classmethod
    def _normalize_notifications_api_url(cls, value: str) -> str:
        return (value or "").strip().rstrip("/")

    @field_validator(
        "rule_sync_max_attempts",
        "downlink_max_attempts",
        "audit_log_retention_days",
        "downlink_max_queue_size",
        "tenant_agent_grpc_port",
    )
    @classmethod
    def _validate_positive_int(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("value must be greater than zero")
        return value

    @field_validator("tenant_health_monitor_host")
    @classmethod
    def _normalize_tenant_health_monitor_host(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("telemetry_edge_url_template")
    @classmethod
    def _normalize_telemetry_edge_url_template(cls, value: str) -> str:
        return (value or "").strip().rstrip("/")

    @field_validator("gateway_ops_tenant_allowlist", mode="before")
    @classmethod
    def _validate_gateway_ops_tenant_allowlist(cls, value: object) -> str:
        raw = "" if value is None else str(value)
        parse_gateway_ops_tenant_allowlist(raw)
        return raw.strip()

    @property
    def gateway_ops_tenant_ids(self) -> frozenset[UUID]:
        return parse_gateway_ops_tenant_allowlist(
            self.gateway_ops_tenant_allowlist
        )

    def credential_secret_for(self, credential_type: str, version: int) -> str:
        """Resolve segredo/pepper da versão para o tipo de credencial."""
        if credential_type == CREDENTIAL_RABBITMQ:
            entries = parse_secret_keyring(self.rabbitmq_tenant_secrets)
            return resolve_keyring_secret(
                entries,
                version,
                fallback_secret=self.rabbitmq_tenant_secret,
                env_name="RABBITMQ_TENANT_SECRETS",
            )
        if credential_type == CREDENTIAL_MQTT:
            entries = parse_secret_keyring(self.mosquitto_tenant_secrets)
            return resolve_keyring_secret(
                entries,
                version,
                fallback_secret=self.mosquitto_tenant_secret,
                env_name="MOSQUITTO_TENANT_SECRETS",
            )
        if credential_type == CREDENTIAL_APP_SERVICE_TOKEN:
            entries = parse_secret_keyring(self.app_service_token_secrets)
            return resolve_keyring_secret(
                entries,
                version,
                fallback_secret=self.app_service_token_pepper,
                env_name="APP_SERVICE_TOKEN_SECRETS",
            )
        raise ValueError(f"unsupported credential type: {credential_type}")

    def telemetry_edge_url_for_app(self, app_id: uuid.UUID) -> str:
        """Deriva a URL do edge do tenant a partir do template configurado."""
        template = self.telemetry_edge_url_template
        if not template:
            return ""
        return template.format(app_id=str(app_id)).rstrip("/")


settings = ControleSettings()  # type: ignore[call-arg]


def _tenant_edge_base_url(db: Session, app_id: uuid.UUID) -> str:
    """URL do telemetry_edge do tenant; ``503`` se não configurada."""
    instance = db.scalar(
        select(ApplicationInstance).where(ApplicationInstance.app_id == app_id)
    )
    base_url = (
        (instance.telemetry_edge_url if instance is not None else None) or ""
    ).strip()
    if not base_url:
        base_url = settings.telemetry_edge_url_for_app(app_id)
    base_url = base_url.rstrip("/")
    if not base_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry edge not configured for application",
        )
    return base_url
