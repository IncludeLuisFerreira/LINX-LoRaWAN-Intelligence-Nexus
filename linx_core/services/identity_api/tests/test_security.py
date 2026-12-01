from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from linx_shared.models.user import User

from identity_api.config import settings
from identity_api.security import (
    create_access_token,
    create_refresh_token,
    ensure_service_token_configured,
    hash_password,
    verify_password,
    verify_service_token,
)


def _public_key() -> str:
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    return (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


def _claims(token: str) -> dict:
    return jwt.decode(token, _public_key(), algorithms=["RS256"])


def _user(is_admin: bool = False) -> User:
    return User(
        id=uuid4(),
        email="user@example.com",
        password_hash="unused",
        is_admin=is_admin,
    )


def test_verify_password_accepts_matching_hash():
    hashed = hash_password("secret12345")
    assert verify_password("secret12345", hashed) is True


def test_verify_password_rejects_wrong_password():
    hashed = hash_password("secret12345")
    assert verify_password("wrong", hashed) is False


def test_verify_password_rejects_malformed_hash():
    assert verify_password("secret12345", "not-a-hash") is False


def test_access_token_has_expected_claims_and_ttl():
    user = _user(is_admin=True)
    claims = _claims(create_access_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["email"] == "user@example.com"
    assert claims["is_admin"] is True
    assert claims["type"] == "access"
    assert claims["exp"] - claims["iat"] == 900
    assert "jti" not in claims
    assert "permissions" not in claims


def test_refresh_token_has_jti_and_ttl():
    user = _user()
    claims = _claims(create_refresh_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["type"] == "refresh"
    assert claims["exp"] - claims["iat"] == 604800
    assert UUID(claims["jti"]).version == 4


def test_refresh_jti_is_unique_per_issue():
    user = _user()
    first = _claims(create_refresh_token(user))["jti"]
    second = _claims(create_refresh_token(user))["jti"]
    assert first != second


def test_tokens_use_rs256():
    user = _user()
    assert (
        jwt.get_unverified_header(create_access_token(user))["alg"] == "RS256"
    )
    assert (
        jwt.get_unverified_header(create_refresh_token(user))["alg"] == "RS256"
    )


def test_ensure_service_token_configured_strips_whitespace(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", f"  {'x' * 32}  ")

    ensure_service_token_configured()


def test_verify_service_token_accepts_clean_token_when_config_padded(
    monkeypatch,
):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", f"  {'x' * 32}  ")

    verify_service_token(x_service_token="x" * 32)


def test_verify_service_token_rejects_wrong_token(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", "x" * 32)

    with pytest.raises(HTTPException) as exc:
        verify_service_token(x_service_token="y" * 32)

    assert exc.value.status_code == 401
