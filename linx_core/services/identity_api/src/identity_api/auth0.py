"""Cliente OAuth/OIDC mínimo para o Auth0 da SPA do cliente.

O browser faz Authorization Code + PKCE e envia `code`/`code_verifier` para
o `identity_api`. Este módulo troca o code no Auth0 (server-side), valida a
assinatura/issuer/audience/nonce do `id_token` via JWKS e valida o access
token JWT da API. O token devolvido à SPA é sempre um access JWT emitido
pelo `identity_api` — o `control_api` não precisa aceitar tokens do Auth0.
"""

from __future__ import annotations

from functools import lru_cache

import httpx
import jwt
from jwt import PyJWKClient

from identity_api.config import settings

DEFAULT_TIMEOUT_SECONDS = 10.0
ID_TOKEN_REQUIRED_CLAIMS = ("exp", "iat", "aud", "iss", "sub")
ACCESS_TOKEN_REQUIRED_CLAIMS = ("exp", "iat", "aud", "iss", "sub")


class Auth0ConfigError(RuntimeError):
    """Auth0 não está configurado no ambiente."""


class Auth0AuthError(RuntimeError):
    """Falha no fluxo OAuth/OIDC do Auth0."""


def ensure_configured() -> None:
    if not settings.auth0_enabled:
        raise Auth0ConfigError(
            "Auth0 is not configured (AUTH0_DOMAIN/CLIENT_ID/AUDIENCE)"
        )


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(settings.auth0_jwks_url, cache_keys=True)


def exchange_code(
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> dict:
    """Troca o authorization code do Auth0 por tokens (PKCE)."""
    ensure_configured()
    data = {
        "grant_type": "authorization_code",
        "client_id": settings.auth0_client_id,
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
    }
    # A SPA usa PKCE sem segredo. Para um client "Regular Web Application"
    # configurado no mesmo tenant, o segredo é opcional.
    if settings.auth0_client_secret:
        data["client_secret"] = settings.auth0_client_secret

    try:
        response = httpx.post(
            settings.auth0_token_url,
            data=data,
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise Auth0AuthError("Auth0 token endpoint unavailable") from exc

    if response.status_code >= 400:
        raise Auth0AuthError(
            f"Auth0 token exchange failed: {response.status_code}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise Auth0AuthError("Auth0 token response is invalid")
    return payload


def _verify_jwt(
    token: str,
    *,
    audience: str,
    required_claims: tuple[str, ...],
    error_message: str,
) -> dict:
    ensure_configured()
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=settings.auth0_issuer,
            audience=audience,
            options={"require": list(required_claims)},
        )
    except jwt.PyJWTError as exc:
        raise Auth0AuthError(error_message) from exc
    return claims


def verify_id_token(id_token: str, expected_nonce: str) -> dict:
    """Valida o id_token do Auth0 e o nonce gerado pela SPA."""
    claims = _verify_jwt(
        id_token,
        audience=settings.auth0_client_id,
        required_claims=ID_TOKEN_REQUIRED_CLAIMS,
        error_message="Auth0 id_token is invalid",
    )
    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or nonce != expected_nonce:
        raise Auth0AuthError("Auth0 nonce mismatch")
    return claims


def verify_access_token(access_token: str) -> dict:
    """Valida o access token JWT emitido para a API configurada.

    Garante que a audience do Auth0 está configurada e que o tenant emite
    JWT (não token opaco), alinhado à configuração exigida pela SPA.
    """
    return _verify_jwt(
        access_token,
        audience=settings.auth0_audience,
        required_claims=ACCESS_TOKEN_REQUIRED_CLAIMS,
        error_message="Auth0 access_token is invalid or not a JWT",
    )
