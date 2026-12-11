from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from linx_shared.core.config import settings as shared_settings
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User

from identity_api.config import settings
from identity_api.main import app
from identity_api.redis_client import get_redis
from identity_api.routes.cognito_auth import _provision_tenant
from identity_api.security import (
    create_cognito_exchange_token,
    create_website_session,
    hash_password,
)

client = TestClient(app)


class FakeRedis:
    def __init__(self) -> None:
        self.keys: set[str] = set()

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys.add(key)
        return True


def _configure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "cognito_domain", "linx-dev-test")
    monkeypatch.setattr(settings, "cognito_client_id", "client-123")
    monkeypatch.setattr(settings, "cognito_user_pool_id", "us-east-2_TEST")
    monkeypatch.setattr(settings, "cognito_region", "us-east-2")
    monkeypatch.setattr(settings, "site_url", "http://localhost:4321")
    monkeypatch.setattr(settings, "platform_app_url", "http://localhost:5173")
    monkeypatch.setattr(settings, "post_login_redirect", "/")


def _user(db_session, email: str = "user@example.com") -> User:
    user = User(
        email=email,
        password_hash=hash_password("secret-password"),
        email_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _fake_provision(db_session):
    def provision(user_id, name: str, description: str):
        tenant = Tenant(id=uuid4(), name=name, description=description)
        db_session.add(tenant)
        db_session.add(
            TenantUser(
                tenant_id=tenant.id,
                user_id=user_id,
                is_admin=True,
            )
        )
        db_session.flush()
        return tenant.id

    return provision


def test_me_requires_session():
    response = client.get("/api/auth/me")

    assert response.status_code == 401


def test_me_returns_user_and_tenant(db_session):
    user = _user(db_session)
    tenant = Tenant(id=uuid4(), name="Tenant Teste")
    db_session.add(tenant)
    db_session.add(
        TenantUser(tenant_id=tenant.id, user_id=user.id, is_admin=True)
    )
    db_session.commit()

    token = create_website_session(user, tenant.id, name="User Teste")
    response = client.get(
        "/api/auth/me",
        cookies={"linx_session": token},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == user.email
    assert body["user"]["name"] == "User Teste"
    assert body["tenant"]["id"] == str(tenant.id)


def test_exchange_code_returns_own_jwt(db_session):
    user = _user(db_session, email="exchange@example.com")
    code = create_cognito_exchange_token(user, None)
    app.dependency_overrides[get_redis] = lambda: FakeRedis()
    try:
        response = client.post(
            "/api/v1/auth/cognito/exchange",
            json={"code": code},
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert "refresh_token" in response.cookies


def test_exchange_code_cannot_be_reused(db_session):
    user = _user(db_session, email="replay@example.com")
    code = create_cognito_exchange_token(user, None)
    redis = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        first = client.post(
            "/api/v1/auth/cognito/exchange",
            json={"code": code},
        )
        second = client.post(
            "/api/v1/auth/cognito/exchange",
            json={"code": code},
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)

    assert first.status_code == 200
    assert second.status_code == 401


def test_login_rejects_open_redirect(monkeypatch):
    _configure(monkeypatch)

    platform = client.get(
        "/api/auth/login",
        params={
            "mode": "platform",
            "redirect_to": "/\\evil.example/callback",
        },
        follow_redirects=False,
    )
    site = client.get(
        "/api/auth/login",
        params={"mode": "site", "redirect_to": "/\\evil.example"},
        follow_redirects=False,
    )
    allowed = client.get(
        "/api/auth/login",
        params={"mode": "site", "redirect_to": "/about"},
        follow_redirects=False,
    )

    assert platform.status_code == 400
    assert site.status_code == 400
    assert allowed.status_code == 302


def test_login_platform_defaults_to_platform_app_callback(monkeypatch):
    _configure(monkeypatch)

    response = client.get(
        "/api/auth/login",
        params={"mode": "platform"},
        follow_redirects=False,
    )

    assert response.status_code == 302
    redirect_cookie = response.cookies.get("linx_oauth_redirect_to")
    assert redirect_cookie is not None
    assert redirect_cookie.strip('"') == "http://localhost:5173/auth/callback"


def test_login_platform_requires_platform_app_url(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "platform_app_url", "")

    response = client.get(
        "/api/auth/login",
        params={"mode": "platform"},
        follow_redirects=False,
    )

    assert response.status_code == 503


def test_callback_rejects_state_mismatch(monkeypatch):
    _configure(monkeypatch)
    login = client.get("/api/auth/login", follow_redirects=False)

    response = client.get(
        "/api/auth/callback?code=abc&state=wrong",
        cookies=login.cookies,
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert "auth_error=invalid_state" in response.headers["location"]


def test_platform_error_redirects_to_spa(monkeypatch):
    _configure(monkeypatch)
    login = client.get(
        "/api/auth/login",
        params={
            "mode": "platform",
            "redirect_to": "http://localhost:5173/auth/callback",
        },
        follow_redirects=False,
    )

    response = client.get(
        "/api/auth/callback?code=abc&state=wrong",
        cookies=login.cookies,
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"].startswith(
        "http://localhost:5173/auth/callback?auth_error=invalid_state"
    )


def test_callback_rejects_unverified_email(db_session, monkeypatch):
    _configure(monkeypatch)
    login = client.get("/api/auth/login", follow_redirects=False)
    state = login.cookies["linx_oauth_state"]
    nonce = login.cookies["linx_oauth_nonce"]
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.exchange_code",
        lambda code, verifier: {"id_token": "id-token"},
    )
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.verify_id_token",
        lambda token, expected_nonce: {
            "sub": str(uuid4()),
            "email": "unverified@example.com",
            "email_verified": False,
            "nonce": nonce,
        },
    )

    response = client.get(
        f"/api/auth/callback?code=abc&state={state}",
        cookies=login.cookies,
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert "auth_error=unverified_email" in response.headers["location"]
    assert (
        db_session.query(User)
        .filter(User.email == "unverified@example.com")
        .count()
        == 0
    )


def test_login_redirects_to_hosted_ui(monkeypatch):
    _configure(monkeypatch)

    response = client.get("/api/auth/login?signup=1", follow_redirects=False)

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(
        "https://linx-dev-test.auth.us-east-2.amazoncognito.com/signup?"
    )
    assert response.cookies.get("linx_oauth_state")
    assert response.cookies.get("linx_oauth_verifier")


def test_callback_creates_user_and_tenant(db_session, monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth._provision_tenant",
        _fake_provision(db_session),
    )
    login = client.get("/api/auth/login", follow_redirects=False)
    state = login.cookies["linx_oauth_state"]
    nonce = login.cookies["linx_oauth_nonce"]

    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.exchange_code",
        lambda code, verifier: {"id_token": "id-token"},
    )
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.verify_id_token",
        lambda token, expected_nonce: {
            "sub": str(uuid4()),
            "email": "signup@example.com",
            "email_verified": True,
            "name": "Signup",
            "nonce": nonce,
        },
    )

    response = client.get(
        f"/api/auth/callback?code=abc&state={state}",
        cookies=login.cookies,
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/"
    assert response.cookies.get("linx_session")

    user = (
        db_session.query(User).filter(User.email == "signup@example.com").one()
    )
    membership = (
        db_session.query(TenantUser)
        .filter(TenantUser.user_id == user.id)
        .one()
    )
    assert membership.is_admin is True


def test_provision_tenant_retries_timeout(monkeypatch):
    tenant_id = uuid4()
    calls: list[dict] = []

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"id": str(tenant_id)}

    def post(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise httpx.TimeoutException("timeout")
        return _Response()

    monkeypatch.setattr("identity_api.routes.cognito_auth.httpx.post", post)

    result = _provision_tenant(uuid4(), "Workspace", "")

    assert result == tenant_id
    assert isinstance(result, UUID)
    assert len(calls) == 2
    assert calls[0]["headers"]["X-Service-Token"] == (
        shared_settings.service_token.strip()
    )


def test_provision_tenant_returns_502_after_two_timeouts(monkeypatch):
    calls: list[dict] = []

    def post(*args, **kwargs):
        calls.append(kwargs)
        raise httpx.TimeoutException("timeout")

    monkeypatch.setattr("identity_api.routes.cognito_auth.httpx.post", post)

    with pytest.raises(HTTPException) as exc_info:
        _provision_tenant(uuid4(), "Workspace", "")

    assert exc_info.value.status_code == 502
    assert len(calls) == 2


def test_provision_tenant_does_not_retry_non_timeout_error(monkeypatch):
    calls: list[dict] = []

    def post(*args, **kwargs):
        calls.append(kwargs)
        raise httpx.ConnectError(
            "connection refused", request=httpx.Request("POST", "http://x")
        )

    monkeypatch.setattr("identity_api.routes.cognito_auth.httpx.post", post)

    with pytest.raises(HTTPException) as exc_info:
        _provision_tenant(uuid4(), "Workspace", "")

    assert exc_info.value.status_code == 502
    assert len(calls) == 1


def test_provision_tenant_sends_normalized_service_token(monkeypatch):
    token = "x" * 32
    monkeypatch.setattr(shared_settings, "service_token", f"  {token}  ")
    calls: list[dict] = []

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"id": str(uuid4())}

    def post(*args, **kwargs):
        calls.append(kwargs)
        return _Response()

    monkeypatch.setattr("identity_api.routes.cognito_auth.httpx.post", post)

    _provision_tenant(uuid4(), "Workspace", "")

    assert calls[0]["headers"]["X-Service-Token"] == token


def test_callback_redirects_when_provisioning_fails(db_session, monkeypatch):
    _configure(monkeypatch)

    def fail(user_id, name: str, description: str):
        from fastapi import HTTPException

        raise HTTPException(status_code=502, detail="down")

    monkeypatch.setattr(
        "identity_api.routes.cognito_auth._provision_tenant", fail
    )
    login = client.get("/api/auth/login", follow_redirects=False)
    state = login.cookies["linx_oauth_state"]
    nonce = login.cookies["linx_oauth_nonce"]
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.exchange_code",
        lambda code, verifier: {"id_token": "id-token"},
    )
    monkeypatch.setattr(
        "identity_api.routes.cognito_auth.cognito.verify_id_token",
        lambda token, expected_nonce: {
            "sub": str(uuid4()),
            "email": "provision-fail@example.com",
            "email_verified": True,
            "nonce": nonce,
        },
    )

    response = client.get(
        f"/api/auth/callback?code=abc&state={state}",
        cookies=login.cookies,
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert "auth_error=provisioning_failed" in response.headers["location"]
