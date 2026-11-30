"""Autenticação do plano de controle: JWT de usuário x token de serviço."""

import time
from collections.abc import Generator
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.db.base import engine, get_db
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.main import app
from tests.auth import AUTH

client = TestClient(app)
auth_client = TestClient(app, headers=AUTH)

TENANT_URL = "/api/v1/tenant"
USER_URL = "/api/v1/user"
LOGIN_URL = "/api/v1/auth/login"


@pytest.fixture(autouse=True)
def db_connection() -> Generator[Connection, None, None]:
    """Isola cada teste em uma transação revertida ao final."""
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


def _create_user(
    email: str = "jwt@example.com", password: str = "secret12345"
) -> dict:
    response = auth_client.post(
        USER_URL,
        json={"email": email, "password": password},
    )
    assert response.status_code == 201
    return response.json()


def _login(email: str, password: str = "secret12345") -> str:
    response = client.post(
        LOGIN_URL,
        json={"email": email, "password": password},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def _promote(user_id: str) -> None:
    response = auth_client.patch(
        f"{USER_URL}/{user_id}", json={"role": "admin"}
    )
    assert response.status_code == 200


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _access_token(claims: dict) -> str:
    return jwt.encode(
        claims,
        identity_settings.jwt_private_key,
        algorithm="RS256",
    )


def test_access_token_authenticates_protected_route():
    user = _create_user(email="auth-route@example.com")
    token = _login(user["email"])

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 200


def test_service_token_still_authenticates_protected_route():
    response = auth_client.get(TENANT_URL)

    assert response.status_code == 200


def test_missing_credentials_returns_401():
    response = client.get(TENANT_URL)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_user_list_with_non_admin_token_returns_403():
    user = _create_user(email="member-jwt@example.com")
    token = _login(user["email"])

    response = client.get(USER_URL, headers=_auth_header(token))

    assert response.status_code == 403
    assert response.json() == {"detail": "Admin privileges required"}


def test_user_list_with_admin_token_returns_200():
    user = _create_user(email="admin-jwt@example.com")
    _promote(user["id"])
    token = _login(user["email"])

    response = client.get(USER_URL, headers=_auth_header(token))

    assert response.status_code == 200


def test_refresh_token_is_rejected_as_bearer():
    user = _create_user(email="refresh-jwt@example.com")
    login_response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )
    assert login_response.status_code == 200
    refresh = login_response.cookies["refresh_token"]

    response = client.get(TENANT_URL, headers=_auth_header(refresh))

    assert response.status_code == 401


def test_invalid_access_token_returns_401():
    response = client.get(TENANT_URL, headers=_auth_header("not-a-jwt"))

    assert response.status_code == 401


def test_expired_access_token_returns_401():
    user = _create_user(email="expired-jwt@example.com")
    token = _access_token(
        {
            "sub": user["id"],
            "type": "access",
            "exp": int(time.time()) - 60,
        }
    )

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 401


def test_token_with_wrong_algorithm_returns_401():
    token = jwt.encode(
        {"sub": str(uuid4()), "type": "access"},
        "secret",
        algorithm="HS256",
    )

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 401


@pytest.mark.parametrize(
    "claims",
    [
        {"type": "access"},
        {"sub": str(uuid4()), "type": "access"},
        {"sub": "not-a-uuid", "type": "access"},
        {"sub": str(uuid4()), "type": "refresh"},
    ],
    ids=["missing-sub", "unknown-user", "malformed-sub", "refresh-type"],
)
def test_invalid_access_token_claims_return_401(claims):
    token = _access_token(claims)

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 401


def test_inactive_user_access_token_returns_401():
    user = _create_user(email="inactive-jwt@example.com")
    token = _login(user["email"])

    deleted = auth_client.delete(f"{USER_URL}/{user['id']}")
    assert deleted.status_code == 204

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 401
