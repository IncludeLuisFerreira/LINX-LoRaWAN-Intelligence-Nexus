"""Integração real #446: identity_api grava, control_api valida no mesmo Redis.

Usa dois clientes Redis reais e independentes (um do identity via dependency
override, outro do control via ``get_auth_redis``/``AUTH_REDIS_URL``) apontando
para o MESMO Redis/DB 1. Não usa fakeredis.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Generator
from pathlib import Path
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from linx_shared.db.base import engine, get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from redis import Redis
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

# control_api não é dependência instalada do pacote identity; aponta para a
# fonte irmã e fornece as envs mínimas de ControleSettings antes do import.
_CONTROL_SRC = Path(__file__).resolve().parents[2] / "control_api" / "src"
if str(_CONTROL_SRC) not in sys.path:
    sys.path.insert(0, str(_CONTROL_SRC))

_PRIVATE_KEY = os.environ["JWT_PRIVATE_KEY"]
_PUBLIC_KEY = (
    serialization.load_pem_private_key(_PRIVATE_KEY.encode(), password=None)
    .public_key()
    .public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    .decode()
)
os.environ.setdefault("JWT_PUBLIC_KEY", _PUBLIC_KEY)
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
os.environ.setdefault("GRPC_ENABLED", "false")

from control_api import redis_client as control_redis_client  # type: ignore[import-not-found]  # noqa: E402
from control_api.auth import (  # type: ignore[import-not-found]  # noqa: E402
    require_access_token,
)
from control_api.revocation import (  # type: ignore[import-not-found]  # noqa: E402
    bump_tenant_version,
    validate_access_claims,
    validate_tenant_version,
)

from identity_api.main import app  # noqa: E402
from identity_api.redis_client import get_redis  # noqa: E402
from identity_api.security import (  # noqa: E402
    ACCESS_TOKEN_AUDIENCE,
    JWT_ISSUER,
)
from tests.auth import AUTH  # noqa: E402

AUTH_REDIS_URL = os.environ.get("AUTH_REDIS_URL", "redis://localhost:6379/1")
client = TestClient(app)
LOGIN_URL = "/api/v1/auth/login"
LOGOUT_URL = "/api/v1/auth/logout"
CSRF_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def real_redis_clients() -> Generator[tuple[Redis, Redis], None, None]:
    identity_client = Redis.from_url(AUTH_REDIS_URL, decode_responses=True)
    control_client = control_redis_client.get_auth_redis()
    assert identity_client.ping()
    assert control_client.ping()
    assert identity_client.connection_pool.connection_kwargs["db"] == 1
    assert control_client.connection_pool.connection_kwargs["db"] == 1
    previous_override = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: identity_client
    try:
        yield identity_client, control_client
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous_override
        identity_client.close()


@pytest.fixture
def db_connection() -> Generator[Connection, None, None]:
    connection = engine.connect()
    transaction = connection.begin()

    def override_get_db() -> Generator[Session, None, None]:
        session = Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    yield connection
    app.dependency_overrides.pop(get_db, None)
    transaction.rollback()
    connection.close()


def _create_user(email: str) -> dict:
    response = client.post(
        "/api/v1/user",
        json={"email": email, "password": "secret12345"},
        headers=AUTH,
    )
    assert response.status_code == 201
    return response.json()


def _login(email: str) -> tuple[str, str]:
    response = client.post(
        LOGIN_URL,
        json={"email": email, "password": "secret12345"},
    )
    assert response.status_code == 200
    client.cookies.clear()
    return response.cookies["refresh_token"], response.json()["access_token"]


def _decode(token: str) -> dict:
    return jwt.decode(
        token,
        _PUBLIC_KEY,
        algorithms=["RS256"],
        issuer=JWT_ISSUER,
        audience=ACCESS_TOKEN_AUDIENCE,
    )


def _credentials(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_shared_redis_revocation_seen_between_identity_and_control(
    real_redis_clients, db_connection
):
    identity_redis, control_client = real_redis_clients
    email = f"redis-shared-{uuid4().hex[:8]}@example.com"
    user = _create_user(email)
    user_id = UUID(user["id"])

    try:
        # 1. Access emitido pelo identity valida no control (mesmo Redis/DB).
        refresh, access = _login(email)
        claims = _decode(access)
        control_redis_client.get_auth_redis().ping()
        validate_access_claims(claims, control_client)
        assert require_access_token(
            _credentials(access), redis=control_client
        )["sub"] == str(user_id)

        # 2. tenant_ver emitido pelo identity (0) e bump via control.
        tenant_id = uuid4()
        session = Session(
            bind=db_connection, join_transaction_mode="create_savepoint"
        )
        try:
            session.add(
                Tenant(id=tenant_id, name="Shared Redis", description="")
            )
            session.add(
                TenantUser(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    is_admin=False,
                )
            )
            session.commit()
        finally:
            session.close()

        _refresh2, access2 = _login(email)
        claims2 = _decode(access2)
        assert claims2["tenant_ver"] == {str(tenant_id): 0}
        validate_tenant_version(claims2, tenant_id, control_client)

        assert bump_tenant_version(control_client, user_id, tenant_id) == 1
        assert (
            identity_redis.get(f"auth:tenant_ver:{user_id}:{tenant_id}") == "1"
        )
        with pytest.raises(Exception) as exc:
            validate_tenant_version(claims2, tenant_id, control_client)
        assert getattr(exc.value, "status_code", None) == 401

        _refresh3, access3 = _login(email)
        validate_tenant_version(_decode(access3), tenant_id, control_client)

        # 3. Logout grava denylist no identity e control rejeita o sid.
        refresh4, access4 = _login(email)
        sid = _decode(access4)["sid"]
        client.cookies.set("refresh_token", refresh4)
        logout = client.post(LOGOUT_URL, headers=CSRF_HEADERS)
        assert logout.status_code == 204
        assert control_client.exists(f"auth:sid:revoked:{sid}") == 1
        with pytest.raises(Exception) as exc:
            validate_access_claims(_decode(access4), control_client)
        assert getattr(exc.value, "status_code", None) == 401

        # 4. Desativação global grava auth:ver exato e control rejeita.
        _refresh5, access5 = _login(email)
        deleted = client.delete(f"/api/v1/user/{user['id']}", headers=AUTH)
        assert deleted.status_code == 204
        assert control_client.get(f"auth:ver:{user_id}") == "1"
        with pytest.raises(Exception) as exc:
            validate_access_claims(_decode(access5), control_client)
        assert getattr(exc.value, "status_code", None) == 401
    finally:
        keys = [
            f"auth:ver:{user_id}",
            (
                f"auth:tenant_ver:{user_id}:{tenant_id}"
                if "tenant_id" in locals()
                else ""
            ),
        ]
        keys = [key for key in keys if key]
        for key in keys:
            control_client.delete(key)
        for key in control_client.scan_iter("auth:sid:revoked:*"):
            control_client.delete(key)
        for key in control_client.scan_iter("refresh:revoked:*"):
            control_client.delete(key)
