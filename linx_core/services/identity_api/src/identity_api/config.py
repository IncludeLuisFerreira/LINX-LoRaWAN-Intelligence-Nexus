import re
from typing import Literal
from urllib.parse import urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from limits import parse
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
from pydantic import Field, ValidationInfo, field_validator, model_validator


class IdentitySettings(Settings):
    environment: Literal["development", "staging", "production"] = (
        "development"
    )
    jwt_private_key: str = Field(default="", repr=False)
    # Nome legado citado na issue #85. Declarado como campo (e não lido de
    # `os.environ` no validador) para que valores vindos de dotenv/.env sejam
    # honrados. O nome canônico continua sendo APP_KEY_ENCRYPTION_KEY.
    encryption_key: str = Field(default="", repr=False)
    app_key_encryption_key: str = Field(default="", repr=False)

    @field_validator("environment", mode="before")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"development", "staging", "production"}:
            raise ValueError(
                "ENVIRONMENT must be one of: development, staging, "
                "production."
            )
        return normalized

    chirpstack_host: str = "localhost:8080"
    chirpstack_api_token: str = ""
    chirpstack_use_tls: bool = True
    chirpstack_ca_cert: str | None = None

    rabbitmq_management_url: str = "http://rabbitmq:15672"
    rabbitmq_admin_user: str = "linx"
    rabbitmq_admin_password: str = ""
    rabbitmq_vhost: str = "/"
    rabbitmq_tenant_secret: str = ""
    rabbitmq_amqp_host: str = "rabbitmq:5672"

    job_max_attempts: int = 3

    # Vazio desabilita o deprovisionamento no delete. O stack que provisiona
    # containers define `docker_provisioner:50052`; stacks sem o serviço
    # continuam podendo excluir aplicações sem depender do Docker.
    provisioner_grpc_host: str = ""
    provisioner_grpc_timeout_seconds: float = 10.0

    # Rate limiting (issue #79). Em produção o storage precisa ser um Redis
    # compartilhado entre réplicas; memory:// fica restrito a dev/staging.
    # A URI pode conter credenciais, então fica fora do `repr`.
    rate_limit_storage_uri: str = Field(default="memory://", repr=False)
    rate_limit_default: str = "100/minute"
    rate_limit_login: str = "10/minute"

    # Redis de aplicação (issue #80). Separado do storage do rate limit:
    # convites ficam no DB 1. A URI pode conter credenciais, então fica fora
    # do `repr`.
    redis_url: str = Field(default="redis://localhost:6379/1", repr=False)

    # Cognito / site institucional. Vazio desabilita as rotas /api/auth/*
    # (o restante do identity_api continua funcionando).
    cognito_domain: str = ""
    cognito_client_id: str = ""
    cognito_client_secret: str = Field(default="", repr=False)
    cognito_region: str = "us-east-2"
    cognito_user_pool_id: str = ""
    site_url: str = "http://localhost:4321"
    allowed_origins: str = ""
    post_login_redirect: str = "/"
    platform_app_url: str = ""

    # Auth0 da SPA do cliente (issue #370). O frontend faz o Authorization
    # Code + PKCE e troca o code aqui; o identity_api valida o id_token e
    # devolve um access JWT da plataforma, então o control_api continua
    # validando apenas os tokens emitidos por este serviço.
    # Vazio (ou audience ausente) desabilita /api/v1/auth/auth0/exchange.
    auth0_domain: str = ""
    auth0_client_id: str = ""
    auth0_client_secret: str = Field(default="", repr=False)
    auth0_audience: str = ""
    auth0_scope: str = "openid profile email"

    @property
    def cognito_enabled(self) -> bool:
        return bool(
            self.cognito_domain
            and self.cognito_client_id
            and self.cognito_user_pool_id
        )

    @property
    def cognito_issuer(self) -> str:
        return (
            f"https://cognito-idp.{self.cognito_region}.amazonaws.com/"
            f"{self.cognito_user_pool_id}"
        )

    @property
    def cognito_hosted_ui_base(self) -> str:
        domain = self.cognito_domain.rstrip("/")
        if "." not in domain:
            domain = f"{domain}.auth.{self.cognito_region}.amazoncognito.com"
        return f"https://{domain}"

    @property
    def auth0_enabled(self) -> bool:
        """Auth0 só está pronto quando domínio, client e audience existem.

        A audience é obrigatória para o Auth0 emitir um access token JWT
        (em vez de um token opaco) para a API da plataforma.
        """
        return bool(
            self.auth0_domain and self.auth0_client_id and self.auth0_audience
        )

    @property
    def auth0_issuer(self) -> str:
        return f"https://{self.auth0_domain}/"

    @property
    def auth0_jwks_url(self) -> str:
        return f"https://{self.auth0_domain}/.well-known/jwks.json"

    @property
    def auth0_token_url(self) -> str:
        return f"https://{self.auth0_domain}/oauth/token"

    @property
    def cookie_secure(self) -> bool:
        return self.site_url.startswith("https://")

    @property
    def allowed_origins_list(self) -> list[str]:
        values = [self.platform_app_url]
        values.extend(self.allowed_origins.split(","))
        origins: list[str] = []
        for value in values:
            cleaned = (value or "").strip().rstrip("/")
            if cleaned and cleaned not in origins:
                origins.append(cleaned)
        return origins

    @field_validator("cognito_domain")
    @classmethod
    def _normalize_cognito_domain(cls, value: str) -> str:
        cleaned = (value or "").strip()
        for prefix in ("https://", "http://"):
            if cleaned.startswith(prefix):
                cleaned = cleaned.removeprefix(prefix)
        return cleaned.rstrip("/")

    @field_validator("auth0_domain")
    @classmethod
    def _normalize_auth0_domain(cls, value: str) -> str:
        cleaned = (value or "").strip()
        for prefix in ("https://", "http://"):
            if cleaned.startswith(prefix):
                cleaned = cleaned.removeprefix(prefix)
        return cleaned.rstrip("/")

    @field_validator("auth0_scope")
    @classmethod
    def _validate_auth0_scope(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("AUTH0_SCOPE must not be empty.")
        if any(part == "" for part in cleaned.split()):
            raise ValueError("AUTH0_SCOPE must be a space-separated list.")
        return cleaned

    @field_validator("cognito_region")
    @classmethod
    def _validate_cognito_region(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if cleaned and not re.fullmatch(r"[a-z]{2}-[a-z]+-\d", cleaned):
            raise ValueError("COGNITO_REGION must look like us-east-2.")
        return cleaned

    @field_validator("site_url")
    @classmethod
    def _validate_site_url(cls, value: str) -> str:
        cleaned = (value or "").strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("SITE_URL must be an absolute http(s) URL.")
        return cleaned

    @field_validator("platform_app_url")
    @classmethod
    def _validate_platform_app_url(cls, value: str) -> str:
        cleaned = (value or "").strip().rstrip("/")
        if not cleaned:
            return ""
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(
                "PLATFORM_APP_URL must be empty or an absolute http(s) URL."
            )
        return cleaned

    @field_validator("allowed_origins")
    @classmethod
    def _validate_allowed_origins(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        for item in cleaned.split(","):
            origin = item.strip().rstrip("/")
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(
                    "ALLOWED_ORIGINS must be a comma-separated list of "
                    "absolute http(s) origins."
                )
        return cleaned

    @field_validator("post_login_redirect")
    @classmethod
    def _validate_post_login_redirect(cls, value: str) -> str:
        cleaned = (value or "/").strip() or "/"
        if not cleaned.startswith("/") or cleaned.startswith("//"):
            raise ValueError("POST_LOGIN_REDIRECT must be a relative path.")
        return cleaned

    @field_validator("jwt_private_key")
    @classmethod
    def _validate_jwt_private_key(cls, value: str) -> str:
        normalized = value.replace("\\n", "\n").strip()
        normalized = require_secret("JWT_PRIVATE_KEY", normalized)
        try:
            key = serialization.load_pem_private_key(
                normalized.encode("utf-8"), password=None
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "JWT_PRIVATE_KEY must be a valid PEM private key."
            ) from exc
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("JWT_PRIVATE_KEY must be an RSA private key.")
        if key.key_size < 2048:
            raise ValueError("JWT_PRIVATE_KEY must be at least 2048 bits.")
        return normalized

    @field_validator("app_key_encryption_key", mode="before")
    @classmethod
    def _validate_app_key_encryption_key(
        cls, value: object, info: ValidationInfo
    ) -> str:
        raw = value if isinstance(value, str) else ""
        if not raw.strip():
            # Compatibilidade com o nome citado na issue #85; o ADR 0001
            # define APP_KEY_ENCRYPTION_KEY como o nome canônico. Lê o campo
            # `encryption_key` (declarado acima) em vez de `os.environ` para
            # respeitar valores carregados de dotenv/.env.
            legacy = info.data.get("encryption_key", "")
            raw = legacy if isinstance(legacy, str) else ""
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
        """Chave mestra decodificada para uso pelo AESGCM."""
        return load_app_key_encryption_key(self.app_key_encryption_key)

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

    @field_validator("provisioner_grpc_host")
    @classmethod
    def _validate_provisioner_grpc_host(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("provisioner_grpc_timeout_seconds")
    @classmethod
    def _validate_provisioner_grpc_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(
                "PROVISIONER_GRPC_TIMEOUT_SECONDS deve ser maior que zero"
            )
        return value

    @field_validator("rate_limit_storage_uri")
    @classmethod
    def _validate_rate_limit_storage_uri(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned.startswith(("memory://", "redis://", "rediss://")):
            raise ValueError(
                "RATE_LIMIT_STORAGE_URI must start with memory://, "
                "redis:// or rediss://."
            )
        return cleaned

    @field_validator("redis_url")
    @classmethod
    def _validate_redis_url(cls, value: str) -> str:
        # Valida no startup o essencial para não trocar o DB dos convites
        # silenciosamente: o rate limit usa o DB 0, os convites usam o DB 1.
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("REDIS_URL must be a redis:// or rediss:// URL.")
        try:
            parsed = urlparse(cleaned)
            port = parsed.port
        except ValueError as exc:
            raise ValueError(
                "REDIS_URL must include a numeric port between 1 and 65535."
            ) from exc
        if parsed.scheme not in {"redis", "rediss"}:
            raise ValueError(
                "REDIS_URL must start with redis:// or rediss://."
            )
        if not parsed.hostname:
            raise ValueError("REDIS_URL must include a hostname.")
        if port is None or not 1 <= port <= 65535:
            raise ValueError(
                "REDIS_URL must include an explicit numeric port between "
                "1 and 65535."
            )
        if parsed.path != "/1":
            raise ValueError(
                "REDIS_URL must point to database 1 (path '/1'); database 0 "
                "is reserved for rate limiting."
            )
        return cleaned

    @field_validator("rate_limit_default", "rate_limit_login")
    @classmethod
    def _validate_rate_limit_value(
        cls, value: str, info: ValidationInfo
    ) -> str:
        # Valida no startup: um typo em RATE_LIMIT_* não pode enfraquecer o
        # limite silenciosamente em runtime.
        cleaned = (value or "").strip()
        env_name = (
            "RATE_LIMIT_DEFAULT"
            if info.field_name == "rate_limit_default"
            else "RATE_LIMIT_LOGIN"
        )
        try:
            parse(cleaned)
        except ValueError as exc:
            raise ValueError(
                f"{env_name} must be a valid rate limit string, "
                "e.g. '100/minute'."
            ) from exc
        return cleaned

    @model_validator(mode="after")
    def _validate_provisioner_service_token(self) -> "IdentitySettings":
        # Host vazio desabilita o deprovisionamento; nesse caso o token não é
        # exigido. Com host configurado, o client gRPC precisa de credencial
        # própria (separada do `service_token` dos containers dos tenants).
        if self.provisioner_grpc_host:
            self.provisioner_service_token = require_secret(
                "PROVISIONER_SERVICE_TOKEN",
                self.provisioner_service_token,
                min_length=32,
            )
        return self

    @model_validator(mode="after")
    def _validate_rate_limit_storage_in_production(
        self,
    ) -> "IdentitySettings":
        # memory:// não é compartilhado entre réplicas: em produção cada
        # instância teria seu próprio contador e o limite seria multiplicado.
        # A checagem é positiva: só redis:// ou rediss:// são aceitos.
        if self.environment == "production" and not (
            self.rate_limit_storage_uri.startswith(("redis://", "rediss://"))
        ):
            raise ValueError(
                "RATE_LIMIT_STORAGE_URI must use Redis (redis:// or "
                "rediss://) in production."
            )
        return self

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        # identity_api constrói a engine de banco; aborta se faltar credencial.
        return require_connection_string("DATABASE_URL", value, ("linx:linx",))

    @field_validator("rabbitmq_admin_password")
    @classmethod
    def _validate_rabbitmq_admin_password(cls, value: str) -> str:
        return require_secret("RABBITMQ_ADMIN_PASSWORD", value)

    @field_validator("rabbitmq_tenant_secret")
    @classmethod
    def _validate_rabbitmq_tenant_secret(cls, value: str) -> str:
        return require_secret("RABBITMQ_TENANT_SECRET", value)

    @field_validator("job_max_attempts")
    @classmethod
    def _validate_job_max_attempts(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("JOB_MAX_ATTEMPTS deve ser maior que zero")
        return value


settings = IdentitySettings()
