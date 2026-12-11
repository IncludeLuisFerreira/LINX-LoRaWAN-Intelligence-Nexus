"""Troca do authorization code do Auth0 por um access JWT da plataforma.

A SPA faz Authorization Code + PKCE diretamente contra o Auth0 (Hosted UI)
e envia `code`/`code_verifier`/`nonce` para cá. O `identity_api` troca o
code server-side, valida o `id_token` (assinatura/issuer/audience/nonce) e
emite o mesmo access JWT usado pelo restante da plataforma. Assim o
`control_api`, o `/auth/ws-ticket` e o RBAC continuam funcionando sem
aceitar tokens do Auth0.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Response, status
from linx_shared.db.base import get_db
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from identity_api import auth0
from identity_api.chirpstack_client import ChirpStackClient
from identity_api.config import settings
from identity_api.dependencies import get_chirpstack_client
from identity_api.federated_identity import resolve_federated_identity
from identity_api.routes.auth import (
    TokenResponse,
    _issue_session,
    login_rate_limit,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Auth0"])


class Auth0ExchangeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    code_verifier: str = Field(min_length=43, max_length=128)
    nonce: str = Field(min_length=1, max_length=256)
    redirect_uri: str = Field(min_length=1, max_length=2048)


def _require_auth0() -> None:
    try:
        auth0.ensure_configured()
    except auth0.Auth0ConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auth0 is not configured",
        ) from exc


def _validated_redirect_uri(value: str) -> str:
    """Aceita apenas `/auth/callback` de uma origem permitida da SPA."""
    parsed = urlparse(value)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.path != "/auth/callback"
        or parsed.params
        or parsed.query
        or parsed.fragment
        or origin not in settings.allowed_origins_list
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_uri inválido.",
        )
    return value


@router.post(
    "/auth0/exchange",
    response_model=TokenResponse,
    responses={
        400: {"description": "Invalid redirect_uri"},
        401: {"description": "Invalid Auth0 code/token"},
        503: {"description": "Auth0 is not configured"},
    },
    dependencies=[Depends(login_rate_limit)],
)
def exchange_auth0_code(
    payload: Auth0ExchangeRequest,
    response: Response,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
) -> TokenResponse:
    _require_auth0()
    redirect_uri = _validated_redirect_uri(payload.redirect_uri)

    try:
        tokens = auth0.exchange_code(
            payload.code,
            payload.code_verifier,
            redirect_uri,
        )
        id_token = tokens.get("id_token")
        access_token = tokens.get("access_token")
        if not isinstance(id_token, str) or not id_token:
            raise auth0.Auth0AuthError("Auth0 id_token ausente")
        if not isinstance(access_token, str) or not access_token:
            raise auth0.Auth0AuthError("Auth0 access_token ausente")

        claims = auth0.verify_id_token(id_token, payload.nonce)
        # Garante que o tenant emite access token JWT para a API configurada
        # (sem audience o Auth0 devolveria um token opaco).
        auth0.verify_access_token(access_token)
    except auth0.Auth0AuthError as exc:
        logger.warning("auth0.exchange_failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Não foi possível validar o login com Auth0.",
        ) from exc

    user, _tenant = resolve_federated_identity(
        db, claims, chirpstack, provider="auth0"
    )
    return _issue_session(user, response, db)
