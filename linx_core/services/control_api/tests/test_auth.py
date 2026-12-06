from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER

from control_api.auth import (
    ensure_service_token_configured,
    require_access_token,
)
from control_api.config import settings


def _request(token: str):
    from fastapi.security import HTTPAuthorizationCredentials

    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_valid_access_token_returns_claims(jwt_private_key):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    assert require_access_token(_request(token))["type"] == "access"


def test_missing_credentials_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(None)
    assert exc.value.status_code == 401


def test_invalid_token_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(_request("not-a-jwt"))
    assert exc.value.status_code == 401


def test_service_token_startup_rejects_blank(monkeypatch):
    monkeypatch.setattr(settings, "service_token", "")
    with pytest.raises(RuntimeError):
        ensure_service_token_configured()


def test_service_token_startup_rejects_placeholder(monkeypatch):
    monkeypatch.setattr(settings, "service_token", "change-me-in-production")
    with pytest.raises(RuntimeError):
        ensure_service_token_configured()


def test_service_token_startup_rejects_short(monkeypatch):
    monkeypatch.setattr(settings, "service_token", "a" * 31)
    with pytest.raises(RuntimeError):
        ensure_service_token_configured()


def test_service_token_startup_accepts_valid(monkeypatch):
    monkeypatch.setattr(settings, "service_token", "a" * 32)
    ensure_service_token_configured()


def test_require_admin_allows_service_token():
    from control_api.auth import require_admin

    assert require_admin(None) is None


def test_require_admin_allows_global_admin_claim():
    from control_api.auth import require_admin

    claims = {"sub": "user-1", "is_admin": True}
    assert require_admin(claims) == claims


def test_require_admin_rejects_non_admin_claim():
    from control_api.auth import require_admin

    with pytest.raises(HTTPException) as exc:
        require_admin({"sub": "user-1", "is_admin": False})
    assert exc.value.status_code == 403
    assert exc.value.detail == "Admin privileges required"
