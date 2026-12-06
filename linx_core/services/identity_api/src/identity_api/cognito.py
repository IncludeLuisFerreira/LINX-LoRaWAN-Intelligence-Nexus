"""Cliente OAuth/OIDC mínimo para a Hosted UI do Amazon Cognito."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from functools import lru_cache

import httpx
import jwt
from jwt import PyJWKClient

from identity_api.config import settings

SCOPES = "openid email profile"


class CognitoConfigError(RuntimeError):
    """Cognito não está configurado no ambiente."""


class CognitoAuthError(RuntimeError):
    """Falha no fluxo OAuth/OIDC do Cognito."""


@dataclass(frozen=True)
class Pkce:
    state: str
    nonce: str
    verifier: str
    challenge: str


def ensure_configured() -> None:
    if not settings.cognito_enabled:
        raise CognitoConfigError("Cognito is not configured")


def new_pkce() -> Pkce:
    state = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(32)
    challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        )
        .decode("ascii")
        .rstrip("=")
    )
    return Pkce(
        state=state, nonce=nonce, verifier=verifier, challenge=challenge
    )


def callback_url() -> str:
    return f"{settings.site_url}/api/auth/callback"


def authorize_url(
    *,
    state: str,
    nonce: str,
    challenge: str,
    signup: bool = False,
) -> str:
    ensure_configured()
    params = {
        "response_type": "code",
        "client_id": settings.cognito_client_id,
        "redirect_uri": callback_url(),
        "scope": SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    path = "/signup" if signup else "/oauth2/authorize"
    query = httpx.QueryParams(params)
    return f"{settings.cognito_hosted_ui_base}{path}?{query}"


def token_endpoint() -> str:
    return f"{settings.cognito_hosted_ui_base}/oauth2/token"


def logout_url(return_to: str | None = None) -> str:
    ensure_configured()
    target = (return_to or settings.site_url).rstrip("/") + "/"
    params = httpx.QueryParams(
        {
            "client_id": settings.cognito_client_id,
            "logout_uri": target,
        }
    )
    return f"{settings.cognito_hosted_ui_base}/logout?{params}"


def exchange_code(code: str, verifier: str) -> dict:
    ensure_configured()
    data = {
        "grant_type": "authorization_code",
        "client_id": settings.cognito_client_id,
        "code": code,
        "redirect_uri": callback_url(),
        "code_verifier": verifier,
    }
    if settings.cognito_client_secret:
        data["client_secret"] = settings.cognito_client_secret

    try:
        response = httpx.post(token_endpoint(), data=data, timeout=10.0)
    except httpx.HTTPError as exc:
        raise CognitoAuthError("Cognito token endpoint unavailable") from exc

    if response.status_code >= 400:
        raise CognitoAuthError(
            f"Cognito token exchange failed: {response.status_code}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise CognitoAuthError("Cognito token response is invalid")
    return payload


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(
        f"{settings.cognito_issuer}/.well-known/jwks.json",
        cache_keys=True,
    )


def verify_id_token(id_token: str, expected_nonce: str) -> dict:
    ensure_configured()
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=settings.cognito_issuer,
            audience=settings.cognito_client_id,
            options={"require": ["exp", "iat", "aud", "iss", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise CognitoAuthError("Cognito id_token is invalid") from exc

    if claims.get("nonce") != expected_nonce:
        raise CognitoAuthError("Cognito nonce mismatch")
    return claims
