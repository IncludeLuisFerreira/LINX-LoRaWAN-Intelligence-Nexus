import os

import pytest
from cryptography.hazmat.primitives import serialization
from pydantic import ValidationError

from identity_api.config import IdentitySettings

_VALID_DB = "postgresql+psycopg://u:p@h:5432/db"
_VALID_ENCRYPTION_KEY = "22" * 32


def _valid_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", _VALID_DB)
    monkeypatch.setenv("RABBITMQ_ADMIN_PASSWORD", "real-admin-pass")
    monkeypatch.setenv("RABBITMQ_TENANT_SECRET", "real-tenant-secret")
    monkeypatch.setenv("JWT_PRIVATE_KEY", os.environ["JWT_PRIVATE_KEY"])
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", _VALID_ENCRYPTION_KEY)


def test_startup_accepts_full_config(monkeypatch):
    _valid_env(monkeypatch)
    settings = IdentitySettings(_env_file=None)
    assert settings.database_url == _VALID_DB
    assert settings.rabbitmq_admin_password == "real-admin-pass"
    assert settings.rabbitmq_tenant_secret == "real-tenant-secret"
    assert settings.job_max_attempts == 3


def test_startup_accepts_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    settings = IdentitySettings(_env_file=None)
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    assert key.key_size >= 2048
    assert "BEGIN" in settings.jwt_private_key
    assert settings.jwt_private_key not in repr(settings)


def test_startup_accepts_app_key_encryption_key(monkeypatch):
    _valid_env(monkeypatch)

    settings = IdentitySettings(_env_file=None)

    assert settings.app_key_encryption_key == _VALID_ENCRYPTION_KEY
    assert settings.app_key_encryption_key_bytes == b"\x22" * 32
    assert settings.app_key_encryption_key not in repr(settings)


def test_startup_accepts_base64_app_key_encryption_key(monkeypatch):
    import base64

    _valid_env(monkeypatch)
    encoded = base64.b64encode(b"k" * 32).decode()
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", encoded)

    settings = IdentitySettings(_env_file=None)

    assert settings.app_key_encryption_key_bytes == b"k" * 32


def test_startup_accepts_legacy_encryption_key_name(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENCRYPTION_KEY", _VALID_ENCRYPTION_KEY)
    monkeypatch.delenv("APP_KEY_ENCRYPTION_KEY", raising=False)

    settings = IdentitySettings(_env_file=None)

    assert settings.app_key_encryption_key_bytes == b"\x22" * 32


def test_startup_reads_legacy_encryption_key_from_dotenv(
    monkeypatch, tmp_path
):
    _valid_env(monkeypatch)
    monkeypatch.delenv("APP_KEY_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    env_file = tmp_path / "identity_api.env"
    env_file.write_text(
        f"ENCRYPTION_KEY={_VALID_ENCRYPTION_KEY}\n", encoding="utf-8"
    )

    settings = IdentitySettings(_env_file=env_file)

    assert settings.encryption_key == _VALID_ENCRYPTION_KEY
    assert settings.app_key_encryption_key == _VALID_ENCRYPTION_KEY
    assert settings.app_key_encryption_key_bytes == b"\x22" * 32


def test_startup_reads_app_key_encryption_key_from_dotenv(
    monkeypatch, tmp_path
):
    _valid_env(monkeypatch)
    monkeypatch.delenv("APP_KEY_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    env_file = tmp_path / "identity_api.env"
    env_file.write_text(
        f"APP_KEY_ENCRYPTION_KEY={_VALID_ENCRYPTION_KEY}\n",
        encoding="utf-8",
    )

    settings = IdentitySettings(_env_file=env_file)

    assert settings.app_key_encryption_key == _VALID_ENCRYPTION_KEY
    assert settings.app_key_encryption_key_bytes == b"\x22" * 32


def test_startup_rejects_missing_app_key_encryption_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("APP_KEY_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)

    with pytest.raises(ValidationError, match="APP_KEY_ENCRYPTION_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_invalid_app_key_encryption_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", "not-a-key")

    with pytest.raises(ValidationError, match="APP_KEY_ENCRYPTION_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_short_app_key_encryption_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", "22" * 16)

    with pytest.raises(ValidationError, match="APP_KEY_ENCRYPTION_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_missing_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("JWT_PRIVATE_KEY", raising=False)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_placeholder_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("JWT_PRIVATE_KEY", "change-me-in-production")
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_invalid_pem_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("JWT_PRIVATE_KEY", "not-a-pem")
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_normalizes_escaped_newlines_in_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    escaped = os.environ["JWT_PRIVATE_KEY"].replace("\n", "\\n")
    monkeypatch.setenv("JWT_PRIVATE_KEY", escaped)
    settings = IdentitySettings(_env_file=None)
    assert "\n" in settings.jwt_private_key
    assert "\\n" not in settings.jwt_private_key


def test_startup_rejects_non_rsa_jwt_private_key(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    _valid_env(monkeypatch)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("JWT_PRIVATE_KEY", pem)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_small_rsa_jwt_private_key(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    _valid_env(monkeypatch)
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("JWT_PRIVATE_KEY", pem)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_missing_rabbitmq_admin_password(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("RABBITMQ_ADMIN_PASSWORD", raising=False)
    with pytest.raises(ValidationError, match="RABBITMQ_ADMIN_PASSWORD"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_placeholder_rabbitmq_admin_password(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("RABBITMQ_ADMIN_PASSWORD", "changeme")
    with pytest.raises(ValidationError, match="RABBITMQ_ADMIN_PASSWORD"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_missing_tenant_secret(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("RABBITMQ_TENANT_SECRET", raising=False)
    with pytest.raises(ValidationError, match="RABBITMQ_TENANT_SECRET"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_missing_database_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_default_database_credentials(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://linx:linx@localhost:5432/linx",
    )
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        IdentitySettings(_env_file=None)


def test_chirpstack_tls_is_enabled_by_default(monkeypatch):
    _valid_env(monkeypatch)

    settings = IdentitySettings(_env_file=None)

    assert settings.chirpstack_use_tls is True


def test_production_rejects_chirpstack_without_tls(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("CHIRPSTACK_USE_TLS", "false")

    with pytest.raises(ValidationError, match="CHIRPSTACK_USE_TLS"):
        IdentitySettings(_env_file=None)


@pytest.mark.parametrize("environment", ["Production", " production "])
def test_production_guard_ignores_case_and_spaces(monkeypatch, environment):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("CHIRPSTACK_USE_TLS", "false")

    with pytest.raises(ValidationError, match="CHIRPSTACK_USE_TLS"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_unknown_environment(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "prod")

    with pytest.raises(ValidationError, match="ENVIRONMENT"):
        IdentitySettings(_env_file=None)


def test_development_allows_chirpstack_without_tls(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("CHIRPSTACK_USE_TLS", "false")

    settings = IdentitySettings(_env_file=None)

    assert settings.chirpstack_use_tls is False


def test_startup_rejects_non_positive_job_max_attempts(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("JOB_MAX_ATTEMPTS", "0")

    with pytest.raises(ValidationError, match="JOB_MAX_ATTEMPTS"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    monkeypatch.setenv(
        "PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef"
    )
    settings = IdentitySettings(_env_file=None)
    assert (
        settings.provisioner_service_token
        == "test-provisioner-token-0123456789abcdef"
    )


def test_startup_rejects_missing_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    with pytest.raises(ValidationError, match="PROVISIONER_SERVICE_TOKEN"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_short_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", "short-token")

    with pytest.raises(ValidationError, match="PROVISIONER_SERVICE_TOKEN"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_placeholder_provisioner_token_when_host_set(
    monkeypatch,
):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", "changeme")

    with pytest.raises(ValidationError, match="placeholder"):
        IdentitySettings(_env_file=None)


def test_startup_strips_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", f"  {'x' * 32}  ")

    settings = IdentitySettings(_env_file=None)

    assert settings.provisioner_service_token == "x" * 32


def test_startup_allows_empty_provisioner_token_when_host_unset(monkeypatch):
    _valid_env(monkeypatch)  # provisioner_grpc_host default ""
    settings = IdentitySettings(_env_file=None)
    assert settings.provisioner_service_token == ""


def test_docker_provisioner_client_uses_provisioner_service_token(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "provisioner:50052")
    monkeypatch.setenv("SERVICE_TOKEN", "s" * 40)
    monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", "p" * 40)

    from identity_api import dependencies

    captured: dict[str, object] = {}

    class RecordingClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        dependencies, "DockerProvisionerClient", RecordingClient
    )
    monkeypatch.setattr(
        dependencies, "settings", IdentitySettings(_env_file=None)
    )

    dependency = dependencies.get_docker_provisioner_client()
    try:
        client = next(dependency)
        assert isinstance(client, RecordingClient)
        assert captured["target"] == "provisioner:50052"
        assert captured["provisioner_service_token"] == "p" * 40
    finally:
        dependency.close()


def test_docker_provisioner_client_is_none_when_host_unset(monkeypatch):
    _valid_env(monkeypatch)

    from identity_api import dependencies

    monkeypatch.setattr(
        dependencies, "settings", IdentitySettings(_env_file=None)
    )

    assert list(dependencies.get_docker_provisioner_client()) == [None]


def test_startup_accepts_memory_rate_limit_in_development(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "memory://"
    assert settings.rate_limit_default == "100/minute"
    assert settings.rate_limit_login == "10/minute"


def test_startup_accepts_rediss_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "rediss://redis:6379/0")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "rediss://redis:6379/0"


def test_startup_trims_rate_limit_values(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "  memory://  ")
    monkeypatch.setenv("RATE_LIMIT_DEFAULT", " 100/minute ")
    monkeypatch.setenv("RATE_LIMIT_LOGIN", " 10/minute ")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "memory://"
    assert settings.rate_limit_default == "100/minute"
    assert settings.rate_limit_login == "10/minute"


@pytest.mark.parametrize(
    ("env_name", "value"),
    [
        ("RATE_LIMIT_LOGIN", "10/minuto"),
        ("RATE_LIMIT_DEFAULT", "cem/minuto"),
    ],
)
def test_startup_rejects_invalid_rate_limit_string(
    monkeypatch, env_name, value
):
    _valid_env(monkeypatch)
    monkeypatch.setenv(env_name, value)

    with pytest.raises(ValidationError, match=env_name):
        IdentitySettings(_env_file=None)


def test_rate_limit_storage_uri_is_hidden_from_repr(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv(
        "RATE_LIMIT_STORAGE_URI", "redis://user:secret@redis:6379/0"
    )

    settings = IdentitySettings(_env_file=None)

    assert "redis://user:secret@redis:6379/0" not in repr(settings)


def test_startup_rejects_memory_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")

    with pytest.raises(ValidationError, match="RATE_LIMIT_STORAGE_URI"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_redis_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "redis://redis:6379/0")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "redis://redis:6379/0"


def test_startup_rejects_invalid_rate_limit_storage(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "http://redis:6379/0")

    with pytest.raises(ValidationError, match="RATE_LIMIT_STORAGE_URI"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/1")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "redis://localhost:6379/1"


def test_startup_trims_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "  redis://redis:6379/1  ")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "redis://redis:6379/1"


def test_startup_rejects_invalid_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "http://redis:6379/1")

    with pytest.raises(ValidationError, match="REDIS_URL"):
        IdentitySettings(_env_file=None)


@pytest.mark.parametrize(
    "value",
    [
        "redis://redis:notaport/1",
        "redis://redis:6379",
        "redis://redis:6379/0",
        "redis://redis:6379/abc",
        "redis://redis:6379/1/extra",
        "redis://:6379/1",
        "",
    ],
)
def test_startup_rejects_invalid_redis_url_shapes(monkeypatch, value):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", value)

    with pytest.raises(ValidationError, match="REDIS_URL"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_rediss_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "rediss://redis:6379/1")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "rediss://redis:6379/1"


def test_startup_does_not_repr_redis_url_credentials(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "redis://user:secret@redis:6379/1")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "redis://user:secret@redis:6379/1"
    assert "user:secret@" not in repr(settings)
