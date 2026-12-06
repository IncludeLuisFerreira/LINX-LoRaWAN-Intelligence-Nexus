import base64
import hashlib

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
