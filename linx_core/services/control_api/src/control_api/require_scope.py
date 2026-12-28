"""Cadeia de autenticação interna edge -> control_api (#367).

As rotas ``/internal/v1/...`` são chamadas apenas pelo integration-edge. Além
do ``X-Edge-Service-Token``, o edge encaminha a identidade já validada da
credencial; o backend **não confia** nela e recarrega a credencial do banco
para revalidar revogação, expiração, aplicação e escopo a cada requisição.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException, Request, status
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.security.internal_signature import (
    EDGE_SIGNATURE_HEADER,
    EDGE_TIMESTAMP_HEADER,
    verify_internal_signature,
)
from linx_shared.security.secrets import app_service_token_matches
from sqlalchemy.orm import Session

from control_api.config import settings

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
CREDENTIAL_ID_HEADER = "X-Linx-Credential-Id"
APP_ID_HEADER = "X-Linx-App-Id"
REQUEST_ID_HEADER = "X-Linx-Request-Id"
CLIENT_IP_HEADER = "X-Linx-Client-IP"


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
    )


def _not_found() -> HTTPException:
    # Aplicação divergente nunca revela a existência de outra app.
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Application not found!",
    )


async def require_edge_token(
    request: Request,
    x_edge_service_token: str | None = Header(
        default=None, alias=EDGE_SERVICE_TOKEN_HEADER
    ),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
    x_edge_timestamp: str | None = Header(
        default=None, alias=EDGE_TIMESTAMP_HEADER
    ),
    x_edge_signature: str | None = Header(
        default=None, alias=EDGE_SIGNATURE_HEADER
    ),
) -> None:
    """Aceita token por aplicação, assinatura HMAC ou token legado."""
    if x_linx_app_id is not None:
        if x_edge_service_token is None:
            raise _unauthorized()
        provided = x_edge_service_token.strip()
        app_id = x_linx_app_id.strip()
        pepper = (settings.app_service_token_pepper or "").strip()
        if (
            not app_id
            or not pepper
            or not app_service_token_matches(provided, app_id, pepper)
        ):
            raise _unauthorized()
        return

    if x_edge_timestamp is not None or x_edge_signature is not None:
        body = await request.body()
        if verify_internal_signature(
            settings.edge_service_token,
            request.method,
            request.url.path,
            body,
            timestamp=x_edge_timestamp,
            signature=x_edge_signature,
        ):
            return
        raise _unauthorized()

    if x_edge_service_token is None:
        raise _unauthorized()
    expected = (settings.edge_service_token or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Edge service token is not configured",
        )
    if not secrets.compare_digest(
        x_edge_service_token.strip().encode("utf-8"),
        expected.encode("utf-8"),
    ):
        raise _unauthorized()


def _is_expired(value: datetime) -> bool:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value <= datetime.now(timezone.utc)


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None


def get_revalidated_credential(
    x_linx_credential_id: str | None = Header(
        default=None, alias=CREDENTIAL_ID_HEADER
    ),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
    db: Session = Depends(get_db),
    _edge: None = Depends(require_edge_token),
) -> ApiCredential:
    """Recarrega a credencial do banco e revalida toda a identidade.

    Ordem de falha: credencial ausente/inválida/revogada/expirada -> ``401``;
    aplicação divergente -> ``404`` (nunca vaza dados de outra app).
    """
    credential_id = _parse_uuid(x_linx_credential_id)
    header_app_id = _parse_uuid(x_linx_app_id)
    if credential_id is None or header_app_id is None:
        raise _unauthorized()

    credential = db.get(ApiCredential, credential_id)
    if credential is None:
        raise _unauthorized()
    if credential.revoked_at is not None:
        raise _unauthorized()
    if credential.expires_at is not None and _is_expired(
        credential.expires_at
    ):
        raise _unauthorized()
    if credential.application_id != header_app_id:
        raise _not_found()

    return credential


def require_scope(scope: str):
    """Dependency factory: exige ``scope`` na credencial revalidada."""

    def dependency(
        credential: ApiCredential = Depends(get_revalidated_credential),
    ) -> ApiCredential:
        if scope not in (credential.scopes or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {scope}",
            )
        return credential

    return dependency
