from linx_shared.core.config import (
    Settings,
    require_connection_string,
    require_secret,
)
from pydantic import field_validator, model_validator


class WorkerSettings(Settings):
    rabbitmq_amqp_url: str = ""
    worker_queue: str = "linx.jobs.provisioning"
    worker_concurrency: int = 4
    worker_prefetch: int = 4
    job_lock_seconds: int = 60
    job_reaper_interval_seconds: int = 60
    outbox_max_attempts: int = 10
    environment: str = "development"
    provisioner_grpc_host: str = "docker_provisioner:50052"
    provisioner_grpc_timeout_seconds: float = 10.0
    provisioner_grpc_ca_cert_path: str = ""
    provisioner_grpc_client_cert_path: str = ""
    provisioner_grpc_client_key_path: str = ""
    provisioner_grpc_allow_insecure: bool = False
    leader_election_enabled: bool = False
    leader_election_lease_name: str = "jobs-worker"
    leader_election_namespace: str = "linx"
    leader_election_identity: str = ""
    leader_election_lease_duration_seconds: int = 15

    @field_validator("environment")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        cleaned = (value or "development").strip().lower()
        if cleaned not in {"development", "staging", "production"}:
            raise ValueError(
                "ENVIRONMENT must be development, staging or production."
            )
        return cleaned

    @field_validator("rabbitmq_amqp_url")
    @classmethod
    def _validate_rabbitmq_amqp_url(cls, value: str) -> str:
        return require_connection_string(
            "RABBITMQ_AMQP_URL",
            value,
            ("guest:guest",),
        )

    @field_validator("provisioner_service_token")
    @classmethod
    def _validate_provisioner_service_token(cls, value: str) -> str:
        return require_secret(
            "PROVISIONER_SERVICE_TOKEN", value, min_length=32
        )

    @field_validator("provisioner_grpc_host")
    @classmethod
    def _validate_provisioner_grpc_host(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError(
                "PROVISIONER_GRPC_HOST is required and must not be empty; "
                "set it in the environment before starting the service."
            )
        return cleaned

    @field_validator(
        "worker_concurrency",
        "worker_prefetch",
        "job_lock_seconds",
        "job_reaper_interval_seconds",
        "outbox_max_attempts",
        "leader_election_lease_duration_seconds",
    )
    @classmethod
    def _validate_positive_int(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("valor deve ser maior que zero")
        return value

    @field_validator("provisioner_grpc_timeout_seconds")
    @classmethod
    def _validate_positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("timeout deve ser maior que zero")
        return value

    @model_validator(mode="after")
    def _validate_provisioner_tls(self) -> "WorkerSettings":
        if self.environment == "production" and (
            self.provisioner_grpc_allow_insecure
        ):
            raise ValueError(
                "PROVISIONER_GRPC_ALLOW_INSECURE não é permitido em "
                "produção."
            )
        return self


settings = WorkerSettings()
