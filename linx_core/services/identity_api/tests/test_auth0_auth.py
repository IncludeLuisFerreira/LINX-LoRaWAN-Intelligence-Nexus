from uuid import uuid4

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from linx_shared.auth import (
    ACCESS_TOKEN_AUDIENCE,
    JWT_ISSUER,
    decode_access_token,
)
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User

from identity_api import auth0
from identity_api.config import settings
from identity_api.main import app
from identity_api.security import JWT_PUBLIC_KEY

client = TestClient(app)

_CODE_VERIFIER = "v" * 43


def _configure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "auth0_domain", "linx-dev.us.auth0.com")
    monkeypatch.setattr(settings, "auth0_client_id", "spa-client-id")
    monkeypatch.setattr(settings, "auth0_audience", "https://api.linx.test")
    monkeypatch.setattr(settings, "platform_app_url", "http://localhost:5173")
    monkeypatch.setattr(settings, "allowed_origins", "")


def _payload(**overrides) -> dict:
    payload = {
        "code": "auth-code",
        "code_verifier": _CODE_VERIFIER,
        "nonce": "nonce-123",
        "redirect_uri": "http://localhost:5173/auth/callback",
    }
    payload.update(overrides)
    return payload


def _fake_tokens() -> dict:
    return {"id_token": "id-token", "access_token": "access-token"}


def _fake_claims(email: str = "auth0@example.com") -> dict:
    return {
        "sub": f"auth0|{uuid4()}",
        "email": email,
        "email_verified": True,
        "nonce": "nonce-123",
    }


def _fake_provision(db_session):
    """Substitui o HTTP para o control_api por um tenant no banco de teste."""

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


def _mock_auth0(monkeypatch, *, email: str = "auth0@example.com") -> None:
    monkeypatch.setattr(
        "identity_api.routes.auth0_auth.auth0.exchange_code",
        lambda code, verifier, redirect_uri: _fake_tokens(),
    )
    monkeypatch.setattr(
        "identity_api.routes.auth0_auth.auth0.verify_id_token",
        lambda token, nonce: _fake_claims(email),
    )
    monkeypatch.setattr(
        "identity_api.routes.auth0_auth.auth0.verify_access_token",
        lambda token: {"sub": "auth0|user"},
    )


def test_exchange_returns_platform_token_and_creates_user(
    db_session, monkeypatch
) -> None:
    _configure(monkeypatch)
    _mock_auth0(monkeypatch)
    monkeypatch.setattr(
        "identity_api.federated_identity._provision_tenant",
        _fake_provision(db_session),
    )

    response = client.post("/api/v1/auth/auth0/exchange", json=_payload())

    assert response.status_code == 200
    body = response.json()
    assert body["access_token"]
    assert body["token_type"] == "bearer"
    assert response.cookies.get("refresh_token")

    user = (
        db_session.query(User).filter(User.email == "auth0@example.com").one()
    )
    membership = (
        db_session.query(TenantUser)
        .filter(TenantUser.user_id == user.id)
        .one()
    )
    assert membership.is_admin is True
    assert user.note == "auth0"

    # O token devolvido é o MESMO contrato validado pelo control_api e usado
    # pelo /auth/ws-ticket — não é um token do Auth0.
    claims = decode_access_token(body["access_token"], JWT_PUBLIC_KEY)
    assert claims["type"] == "access"
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == ACCESS_TOKEN_AUDIENCE
    assert claims["sub"] == str(user.id)

    ticket = client.post(
        "/api/v1/auth/ws-ticket",
        json={"app_id": str(uuid4())},
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert ticket.status_code == 200
    assert ticket.json()["ticket"]


def test_exchange_propagates_tenant_provisioning_failure(
    db_session, monkeypatch
) -> None:
    _configure(monkeypatch)
    _mock_auth0(monkeypatch, email="provision-fail@example.com")

    def fail(user_id, name: str, description: str):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível provisionar o tenant.",
        )

    monkeypatch.setattr(
        "identity_api.federated_identity._provision_tenant", fail
    )

    response = client.post("/api/v1/auth/auth0/exchange", json=_payload())

    assert response.status_code == 502


def test_exchange_rejects_invalid_auth0_token(monkeypatch) -> None:
    _configure(monkeypatch)
    monkeypatch.setattr(
        "identity_api.routes.auth0_auth.auth0.exchange_code",
        lambda code, verifier, redirect_uri: _fake_tokens(),
    )

    def _fail(token, nonce):
        raise auth0.Auth0AuthError("nonce mismatch")

    monkeypatch.setattr(
        "identity_api.routes.auth0_auth.auth0.verify_id_token", _fail
    )

    response = client.post("/api/v1/auth/auth0/exchange", json=_payload())

    assert response.status_code == 401
    assert (
        response.json()["detail"]
        == "Não foi possível validar o login com Auth0."
    )


def test_exchange_requires_configured_auth0(monkeypatch) -> None:
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "auth0_audience", "")

    response = client.post("/api/v1/auth/auth0/exchange", json=_payload())

    assert response.status_code == 503


def test_exchange_rejects_redirect_outside_allowed_origins(
    monkeypatch,
) -> None:
    _configure(monkeypatch)

    response = client.post(
        "/api/v1/auth/auth0/exchange",
        json=_payload(redirect_uri="https://evil.example/auth/callback"),
    )

    assert response.status_code == 400


def test_exchange_rejects_redirect_path_other_than_callback(
    monkeypatch,
) -> None:
    _configure(monkeypatch)

    response = client.post(
        "/api/v1/auth/auth0/exchange",
        json=_payload(redirect_uri="http://localhost:5173/login"),
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "field", ["code", "code_verifier", "nonce", "redirect_uri"]
)
def test_exchange_validates_required_fields(monkeypatch, field) -> None:
    _configure(monkeypatch)
    payload = _payload()
    payload.pop(field)

    response = client.post("/api/v1/auth/auth0/exchange", json=payload)

    assert response.status_code == 422


def test_verify_id_token_requires_matching_nonce(monkeypatch) -> None:
    _configure(monkeypatch)
    monkeypatch.setattr(
        auth0,
        "_verify_jwt",
        lambda token, **kwargs: {"sub": "auth0|user", "nonce": "other"},
    )

    with pytest.raises(auth0.Auth0AuthError):
        auth0.verify_id_token("id-token", "expected")


def test_verify_access_token_uses_api_audience(monkeypatch) -> None:
    _configure(monkeypatch)
    captured: dict = {}

    def _verify(token, **kwargs):
        captured.update(kwargs)
        return {"sub": "auth0|user"}

    monkeypatch.setattr(auth0, "_verify_jwt", _verify)

    auth0.verify_access_token("access-token")

    assert captured["audience"] == "https://api.linx.test"
