import base64
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from identity_api import cognito
from identity_api.config import settings


def _configure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "cognito_domain", "linx-dev-test")
    monkeypatch.setattr(settings, "cognito_client_id", "client-123")
    monkeypatch.setattr(settings, "cognito_user_pool_id", "us-east-2_TEST")
    monkeypatch.setattr(settings, "cognito_region", "us-east-2")
    monkeypatch.setattr(settings, "site_url", "https://site.example")


def test_pkce_challenge_is_s256(monkeypatch):
    _configure(monkeypatch)
    pkce = cognito.new_pkce()
    expected = (
        base64.urlsafe_b64encode(
            hashlib.sha256(pkce.verifier.encode("ascii")).digest()
        )
        .decode("ascii")
        .rstrip("=")
    )

    assert pkce.challenge == expected
    assert pkce.state != pkce.nonce


def test_authorize_url_uses_signup_and_cloudfront_callback(monkeypatch):
    _configure(monkeypatch)
    pkce = cognito.new_pkce()

    url = cognito.authorize_url(
        state=pkce.state,
        nonce=pkce.nonce,
        challenge=pkce.challenge,
        signup=True,
    )

    assert url.startswith(
        "https://linx-dev-test.auth.us-east-2.amazoncognito.com/signup?"
    )
    assert "redirect_uri=https%3A%2F%2Fsite.example%2Fapi%2Fa" in url
    assert "code_challenge_method=S256" in url


def test_logout_url_contains_registered_uri(monkeypatch):
    _configure(monkeypatch)

    url = cognito.logout_url("https://site.example/")

    assert url.startswith(
        "https://linx-dev-test.auth.us-east-2.amazoncognito.com/logout?"
    )
    assert "client_id=client-123" in url
    assert "logout_uri=https%3A%2F%2Fsite.example%2F" in url


class _FakeJwkClient:
    def __init__(self, public_key) -> None:
        self.public_key = public_key

    def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
        return SimpleNamespace(key=self.public_key)


def _id_token(private_pem: str, nonce: str, **overrides) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    claims = {
        "sub": "cognito-user",
        "email": "user@example.com",
        "email_verified": True,
        "nonce": nonce,
        "iss": settings.cognito_issuer,
        "aud": settings.cognito_client_id,
        "iat": now,
        "exp": now + int(timedelta(minutes=5).total_seconds()),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm="RS256")


def test_verify_id_token_accepts_valid_token(monkeypatch):
    _configure(monkeypatch)
    private_key = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setattr(
        cognito,
        "_jwks_client",
        lambda: _FakeJwkClient(private_key.public_key()),
    )
    token = _id_token(private_pem, "nonce-123")

    claims = cognito.verify_id_token(token, "nonce-123")

    assert claims["email"] == "user@example.com"


def test_verify_id_token_rejects_nonce_and_issuer(monkeypatch):
    _configure(monkeypatch)
    private_key = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setattr(
        cognito,
        "_jwks_client",
        lambda: _FakeJwkClient(private_key.public_key()),
    )

    with pytest.raises(cognito.CognitoAuthError):
        cognito.verify_id_token(
            _id_token(private_pem, "nonce-123"), "other-nonce"
        )

    with pytest.raises(cognito.CognitoAuthError):
        cognito.verify_id_token(
            _id_token(private_pem, "nonce-123", iss="https://evil.example"),
            "nonce-123",
        )
