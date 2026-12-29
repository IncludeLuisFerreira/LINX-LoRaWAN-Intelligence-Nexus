from linx_shared.core.config import Settings
from linx_shared.security.credential_rotation import (
    derive_credential,
    parse_secret_keyring,
    resolve_keyring_secret,
)
from pydantic import AliasChoices, Field, field_validator, model_validator


class DockerProvisionerSettings(Settings):
    """Configuração do serviço de provisionamento Docker.

    `app_service_token_pepper` deriva a credencial interna de cada aplicação
    (`APP_SERVICE_TOKEN`); `provisioner_service_token` autentica o gRPC.
    Ambos são validados por `ensure_service_token()` no startup, incluindo o
    guard que rejeita valores iguais e igualdade com o `SERVICE_TOKEN` do
    plano de controle.

    O transporte gRPC usa mTLS obrigatório em produção. `GRPC_ALLOW_INSECURE`
    existe apenas para desenvolvimento/testes locais e é rejeitado quando
    `ENVIRONMENT=production`.
    """

    environment: str = "development"
    grpc_host: str = "0.0.0.0"
    grpc_port: int = 50052
    grpc_tls_ca_cert_path: str = ""
    grpc_tls_cert_chain_path: str = ""
    grpc_tls_private_key_path: str = ""
    grpc_allow_insecure: bool = False
    # Porta legada em texto claro opcional durante a fase 1 do rollout mTLS
    # (somente fora de produção, e apenas com GRPC_ALLOW_INSECURE=true).
    grpc_insecure_port: int = 0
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

    provision_image: str = "linx-tenant-app:latest"
    provision_port_min: int = 8100
    provision_port_max: int = 9100
    provision_bind_host: str = "0.0.0.0"
    provision_network_prefix: str = "linx-app"
    provision_container_port: int = 8000
    provision_user: str = "1000:1000"
    provision_network_internal: bool = True
    # Rede bridge administrativa opcional para egress allowlisted por
    # firewall do host. Vazio = rede da app isolada sem rota externa.
    provision_egress_network: str = ""

    # Limites de isolamento aplicados a cada container de tenant.
    provision_mem_limit: str = "256m"
    provision_cpu_limit: float = 0.25
    provision_pids_limit: int = 128
    provision_read_only_rootfs: bool = True
    provision_tmpfs_size: str = "16m"

    @field_validator("app_service_token_secrets")
    @classmethod
    def _validate_app_service_token_secrets(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if cleaned:
            parse_secret_keyring(cleaned)
        return cleaned

    def app_service_token_for(self, app_id: str, version: int = 1) -> str:
        """Fallback legado: deriva token do pepper da versão informada."""
        entries = parse_secret_keyring(self.app_service_token_secrets)
        secret = resolve_keyring_secret(
            entries,
            version,
            fallback_secret=self.app_service_token_pepper,
            env_name="APP_SERVICE_TOKEN_SECRETS",
        )
        return derive_credential(
            "app_service_token", app_id, secret, version=version
        )

    @field_validator("environment")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        cleaned = (value or "development").strip().lower()
        if cleaned not in {"development", "staging", "production"}:
            raise ValueError(
                "ENVIRONMENT must be development, staging or production."
            )
        return cleaned

    @field_validator(
        "provision_image",
        "provision_bind_host",
        "provision_mem_limit",
        "provision_tmpfs_size",
        "provision_user",
    )
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("provisionamento requer valor não vazio")
        return cleaned

    @field_validator("provision_user")
    @classmethod
    def _validate_non_root_user(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("PROVISION_USER não pode ser vazio")
        uid = cleaned.split(":", 1)[0].strip().lower()
        if uid in {"", "0", "root"}:
            raise ValueError(
                "PROVISION_USER deve ser um usuário não-root (ex.: 1000:1000)"
            )
        return cleaned

    @field_validator("provision_egress_network")
    @classmethod
    def _normalize_egress_network(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("provision_network_prefix")
    @classmethod
    def _validate_network_prefix(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("PROVISION_NETWORK_PREFIX não pode ser vazio")
        # O prefixo vira parte do nome da rede Docker; evita caracteres que
        # quebram a referência usada pelo daemon.
        if any(char.isspace() for char in cleaned):
            raise ValueError(
                "PROVISION_NETWORK_PREFIX não pode conter espaços"
            )
        return cleaned

    @field_validator("provision_port_min", "provision_port_max")
    @classmethod
    def _validate_port_range_value(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("porta deve estar entre 1 e 65535")
        return value

    @field_validator("provision_container_port")
    @classmethod
    def _validate_container_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("porta do container deve estar entre 1 e 65535")
        return value

    @field_validator("grpc_insecure_port")
    @classmethod
    def _validate_optional_port(cls, value: int) -> int:
        if value != 0 and not 1 <= value <= 65535:
            raise ValueError("porta deve estar entre 1 e 65535")
        return value

    @field_validator("provision_cpu_limit")
    @classmethod
    def _validate_cpu_limit(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("PROVISION_CPU_LIMIT deve ser maior que zero")
        return value

    @field_validator("provision_pids_limit")
    @classmethod
    def _validate_pids_limit(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("PROVISION_PIDS_LIMIT deve ser maior que zero")
        return value

    @model_validator(mode="after")
    def _validate_port_range_order(self) -> "DockerProvisionerSettings":
        if self.provision_port_min > self.provision_port_max:
            raise ValueError(
                "PROVISION_PORT_MIN não pode ser maior que "
                "PROVISION_PORT_MAX"
            )
        if self.environment == "production":
            if self.grpc_allow_insecure:
                raise ValueError(
                    "GRPC_ALLOW_INSECURE não é permitido em produção."
                )
            if not self.provision_network_internal:
                raise ValueError(
                    "PROVISION_NETWORK_INTERNAL deve ser true em produção."
                )
            tls_paths = (
                self.grpc_tls_ca_cert_path,
                self.grpc_tls_cert_chain_path,
                self.grpc_tls_private_key_path,
            )
            if not all(path.strip() for path in tls_paths):
                raise ValueError(
                    "Produção exige GRPC_TLS_CA_CERT_PATH, "
                    "GRPC_TLS_CERT_CHAIN_PATH e GRPC_TLS_PRIVATE_KEY_PATH."
                )
        return self


settings = DockerProvisionerSettings()
