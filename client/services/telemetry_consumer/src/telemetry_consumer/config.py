from linx_shared.messaging.events import canonical_exchange
from pydantic import Field, field_validator, model_validator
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
    app_id: str = "app-abc123"
    # Contexto confiável para a dimensão TenantId (nunca vem de payload/query).
    tenant_id: str = ""
    telemetry_service_token: str = ""
    # Chave pública RS256 usada para validar tickets de WebSocket emitidos
    # pelo identity_api. Vazio faz o WS falhar fechado (4401).
    jwt_public_key: str = ""
    rabbit_url: str = ""
    rabbit_prefetch_count: int = 10
    rabbit_connect_max_attempts: int = 5
    rabbit_connect_backoff_seconds: float = 1.0
    consumer_max_retries: int = 3
    consumer_retry_backoff_seconds: float = 1.0
    consumer_retry_backoff_max_seconds: float = 30.0
    consumer_handler_timeout_seconds: float = 30.0
    db_host: str = "timescaledb"
    db_port: int = 5432
    db_user: str = "tenant"
    db_password: str = ""
    db_name: str = "tenantdb"
    # Motor de regras (#94): avaliação best-effort a cada telemetria inserida.
    rules_enabled: bool = True
    rules_refresh_seconds: float = 30.0
    rules_failure_backoff_seconds: float = 5.0
    # ReportViolation (#419): envia cada violação ao control_api. O reporter
    # só é ligado quando target e token estão preenchidos; falha de envio
    # nunca derruba a ingestão.
    control_api_grpc_target: str = ""
    agent_report_token: str = ""
    control_api_grpc_timeout_seconds: float = 5.0
    # Sem TLS configurado, o token só trafega em canal plaintext quando esta
    # flag é explicitamente ligada (default fail closed).
    control_api_grpc_allow_insecure: bool = False
    control_api_grpc_ca_cert_path: str = ""
    control_api_grpc_cert_chain_path: str = ""
    control_api_grpc_private_key_path: str = ""
    # Receptor gRPC do agente do tenant (#418/#98): o control_api envia
    # SyncRule/DeleteRule para cá. Sem APP_SERVICE_TOKEN (derivado da APP_ID)
    # o servidor não sobe (falha fechada, sem porta exposta sem autenticação).
    app_service_token: str = Field(default="", repr=False)
    # Loopback por padrão: o receptor gRPC é plaintext. Expor em rede
    # (ex.: TENANT_AGENT_GRPC_HOST=0.0.0.0 no Compose) é opt-in explícito.
    tenant_agent_grpc_host: str = "127.0.0.1"
    tenant_agent_grpc_port: int = 50053
    http_host: str = "0.0.0.0"
    http_port: int = 8000

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("rabbit_url")
    @classmethod
    def _validate_rabbit_url(cls, value: str) -> str:
        return _require_url("RABBIT_URL", value)

    @field_validator("telemetry_service_token")
    @classmethod
    def _validate_telemetry_service_token(cls, value: str) -> str:
        return _require_secret("TELEMETRY_SERVICE_TOKEN", value)

    @field_validator("jwt_public_key")
    @classmethod
    def _normalize_jwt_public_key(cls, value: str) -> str:
        return (value or "").replace("\\n", "\n").strip()

    @field_validator("db_password")
    @classmethod
    def _validate_db_password(cls, value: str) -> str:
        return _require_secret("DB_PASSWORD", value)

    @field_validator("rules_refresh_seconds")
    @classmethod
    def _validate_rules_refresh_seconds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(
                "RULES_REFRESH_SECONDS must be greater than zero."
            )
        return value

    @field_validator("rules_failure_backoff_seconds")
    @classmethod
    def _validate_rules_failure_backoff_seconds(cls, value: float) -> float:
        if value < 0:
            raise ValueError(
                "RULES_FAILURE_BACKOFF_SECONDS must not be negative."
            )
        return value

    @field_validator("control_api_grpc_target")
    @classmethod
    def _normalize_control_api_grpc_target(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("agent_report_token")
    @classmethod
    def _validate_agent_report_token(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if cleaned and len(cleaned) < 32:
            raise ValueError(
                "AGENT_REPORT_TOKEN must have at least 32 characters."
            )
        return cleaned

    @field_validator("control_api_grpc_timeout_seconds")
    @classmethod
    def _validate_control_api_grpc_timeout_seconds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(
                "CONTROL_API_GRPC_TIMEOUT_SECONDS must be greater than zero."
            )
        return value

    @model_validator(mode="after")
    def _validate_control_api_tls_paths(self) -> "ConsumerSettings":
        paths = {
            "CONTROL_API_GRPC_CA_CERT_PATH": (
                self.control_api_grpc_ca_cert_path
            ),
            "CONTROL_API_GRPC_CERT_CHAIN_PATH": (
                self.control_api_grpc_cert_chain_path
            ),
            "CONTROL_API_GRPC_PRIVATE_KEY_PATH": (
                self.control_api_grpc_private_key_path
            ),
        }
        configured = [name for name, value in paths.items() if value]
        if configured and len(configured) != len(paths):
            missing = sorted(
                name for name, value in paths.items() if not value
            )
            raise ValueError(
                "Configuração mTLS parcial do control_api: configure juntos "
                + ", ".join(missing)
            )
        return self

    @field_validator("app_service_token")
    @classmethod
    def _validate_app_service_token(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        if cleaned.lower() in _PLACEHOLDER_SECRETS:
            raise ValueError(
                "APP_SERVICE_TOKEN uses a forbidden placeholder "
                "value; set a unique secret in the environment."
            )
        if len(cleaned) < 32:
            raise ValueError(
                "APP_SERVICE_TOKEN must have at least 32 characters."
            )
        return cleaned

    @field_validator("tenant_agent_grpc_port")
    @classmethod
    def _validate_tenant_agent_grpc_port(cls, value: int) -> int:
        if not 0 <= value <= 65535:
            raise ValueError(
                "TENANT_AGENT_GRPC_PORT must be between 0 and 65535."
            )
        return value

    @property
    def rabbit_exchange(self) -> str:
        return f"linx.telemetry.{self.app_id}"

    @property
    def queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}"

    @property
    def dead_letter_queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.dlq"

    @property
    def dead_letter_exchange_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.dlx"

    @property
    def binding_key(self) -> str:
        return f"application.{self.app_id}.#"

    @property
    def canonical_exchange_name(self) -> str:
        return canonical_exchange(self.app_id)

    @property
    def canonical_queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.canonical"

    @property
    def canonical_binding_key(self) -> str:
        return f"tenant.{self.app_id}.canonical"
