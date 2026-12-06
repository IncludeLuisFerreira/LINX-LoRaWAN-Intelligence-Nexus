from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    saas_grpc_host: str = "agent_bridge:50051"
    grpc_timeout_seconds: float = 5.0
    config_cache_ttl_seconds: float = 60.0
    grpc_ca_cert_path: str = ""
    grpc_client_cert_path: str = ""
    grpc_client_key_path: str = ""
    # Chave pública RS256 usada para validar JWTs emitidos pelo SaaS.
    jwt_public_key: str = ""
    # Segredo de infraestrutura compartilhado com o SaaS (#84). Não é um JWT
    # de usuário e nunca deve ser enviado ao browser.
    service_token: str = ""
    # Resiliência do cliente gRPC (#339): retry com backoff e circuit breaker.
    grpc_retry_max_attempts: int = 3
    grpc_retry_base_delay_seconds: float = 0.5
    grpc_retry_max_delay_seconds: float = 8.0
    grpc_circuit_breaker_failure_threshold: int = 5
    grpc_circuit_breaker_recovery_seconds: float = 30.0

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )
