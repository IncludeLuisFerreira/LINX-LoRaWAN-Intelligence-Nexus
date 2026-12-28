import os
from collections.abc import Generator

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER


def _generate_jwt_keys() -> tuple[str, str]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        private.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private_pem, public_pem


JWT_PRIVATE_KEY, JWT_PUBLIC_KEY = _generate_jwt_keys()
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx",
)
os.environ["JWT_PUBLIC_KEY"] = JWT_PUBLIC_KEY
os.environ["RULE_SYNC_WORKER_ENABLED"] = "false"
os.environ["DOWNLINK_WORKER_ENABLED"] = "false"
os.environ.setdefault("SERVICE_TOKEN", "test-service-token-0123456789abcdef")
os.environ.setdefault(
    "CHIRPSTACK_API_TOKEN", "test-chirpstack-token-0123456789abcdef"
)
os.environ.setdefault("APP_KEY_ENCRYPTION_KEY", "11" * 32)
os.environ.setdefault("RABBITMQ_ADMIN_PASSWORD", "ci-rabbit-admin-pass")
os.environ.setdefault("RABBITMQ_TENANT_SECRET", "ci-rabbit-tenant-secret")
os.environ.setdefault(
    "PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef"
)
os.environ.setdefault(
    "LINX_KEY_PEPPER", "test-api-key-pepper-0123456789abcdef"
)
os.environ.setdefault(
    "LINX_ENCRYPTION_KEY", "test-linx-encryption-key-0123456789abcdef"
)
os.environ.setdefault(
    "EDGE_SERVICE_TOKEN", "test-edge-service-token-0123456789abcdef"
)
os.environ.setdefault(
    "APP_SERVICE_TOKEN_PEPPER", "test-app-token-pepper-0123456789abcdef"
)
os.environ.setdefault("RABBITMQ_AMQP_URL", "amqp://linx:ci@localhost:5672/")
# O servidor gRPC do processo é coberto pelos testes de integração que
# sobem um servidor real em 127.0.0.1:0; o lifespan do app não sobe gRPC.
os.environ.setdefault("GRPC_ENABLED", "false")


@pytest.fixture(autouse=True)
def _stub_provider_dns(monkeypatch):
    """Evita DNS real nos testes; rebind.example resolve para loopback."""
    import socket

    from linx_shared.schemas import network_connection
    from linx_shared.security.egress import (
        resolve_outbound_target as real_resolve_outbound_target,
    )

    def _addrinfo(*addresses: str):
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                0,
                0,
                "",
                (address, 443),
            )
            for address in addresses
        ]

    def fake_lookup(hostname, *_args):
        if hostname == "rebind.example":
            return _addrinfo("127.0.0.1")
        return _addrinfo("93.184.216.34")

    def fake_resolve(value: str, *, resolver=None):
        return real_resolve_outbound_target(
            value,
            resolver=resolver or fake_lookup,
        )

    monkeypatch.setattr(
        network_connection, "resolve_outbound_target", fake_resolve
    )


@pytest.fixture(scope="session", autouse=True)
def _ensure_schema() -> None:
    """Garante as tabelas mesmo em um Postgres limpo.

    O CI aplica as duas cadeias Alembic, mas o comando de teste documentado
    deve funcionar em um banco vazio. `create_all` é idempotente e inclui
    tenant/application/rule; não substitui migrations em produção.
    """
    import linx_shared.models  # noqa: F401
    from linx_shared.db.base import engine
    from linx_shared.db.base_class import Base

    import control_api.models  # noqa: F401

    Base.metadata.create_all(engine)


@pytest.fixture
def db_session() -> Generator[object, None, None]:
    from linx_shared.db.base import engine, get_db
    from sqlalchemy.orm import Session

    from control_api.main import app

    connection = engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint"
    )

    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    yield session
    app.dependency_overrides.pop(get_db, None)
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def rabbitmq():
    from control_api.dependencies import get_rabbitmq_client
    from control_api.main import app
    from tests.fakes import FakeRabbitMQClient

    fake = FakeRabbitMQClient()

    def override() -> FakeRabbitMQClient:
        return fake

    app.dependency_overrides[get_rabbitmq_client] = override
    yield fake
    app.dependency_overrides.pop(get_rabbitmq_client, None)


@pytest.fixture(autouse=True)
def docker_provisioner():
    from control_api.dependencies import get_docker_provisioner_client
    from control_api.main import app
    from tests.fakes import FakeProvisionerClient

    fake = FakeProvisionerClient()

    def override() -> FakeProvisionerClient:
        return fake

    app.dependency_overrides[get_docker_provisioner_client] = override
    yield fake
    app.dependency_overrides.pop(get_docker_provisioner_client, None)


@pytest.fixture(autouse=True)
def mqtt_admin():
    from control_api.dependencies import get_mqtt_admin_client
    from control_api.main import app
    from tests.fakes import FakeMqttAdminClient

    fake = FakeMqttAdminClient()

    def override() -> FakeMqttAdminClient:
        return fake

    app.dependency_overrides[get_mqtt_admin_client] = override
    yield fake
    app.dependency_overrides.pop(get_mqtt_admin_client, None)


@pytest.fixture
def external_context(db_session):
    """Rota externa interna com ChirpStack falso e uma app/credencial base."""
    import uuid as _uuid

    from linx_shared.models.application import Application
    from linx_shared.models.tenant import Tenant

    from control_api.dependencies import get_chirpstack_client
    from control_api.main import app
    from control_api.redis_client import get_redis
    from control_api.services.api_credential_service import (
        ApiCredentialService,
    )
    from tests.external_helpers import ExternalContext
    from tests.fakes import FakeChirpStackClient

    fake = FakeChirpStackClient()

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override_chirpstack

    tenant = Tenant(id=_uuid.uuid4(), name="ACME")
    application = Application(
        id=_uuid.uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()

    service = ApiCredentialService(redis_client=get_redis())
    try:
        yield ExternalContext(
            db=db_session,
            chirpstack=fake,
            service=service,
            application=application,
            tenant=tenant,
        )
    finally:
        app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture
def jwt_private_key() -> str:
    return JWT_PRIVATE_KEY


@pytest.fixture
def jwt_public_key() -> str:
    return JWT_PUBLIC_KEY


@pytest.fixture
def access_token(jwt_private_key: str) -> str:
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "email": "operador@example.com",
            "is_admin": False,
            "type": "access",
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )


@pytest.fixture
def auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}
