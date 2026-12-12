"""Rotas internas consumidas exclusivamente pelo integration-edge (#367).

Estas rotas nunca são expostas pelo gateway e não aceitam JWT de usuário:
exigem o header ``X-Edge-Service-Token`` comparado em tempo constante com
``EDGE_SERVICE_TOKEN``. A chave de API recebida em ``validate`` nunca é
logada nem persistida.
"""

from __future__ import annotations

import ipaddress
import logging
import secrets
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_request_log import ApiRequestLog
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.api_credentials import (
    ApiCredentialService,
    InvalidApiKeyError,
)
from control_api.config import settings

logger = logging.getLogger(__name__)

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
MAX_USER_AGENT_LENGTH = 512
INVALID_API_KEY_DETAIL = "Invalid API key"


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
    )


def require_edge_token(
    x_edge_service_token: str | None = Header(
        default=None, alias=EDGE_SERVICE_TOKEN_HEADER
    ),
) -> None:
    """Aceita apenas o token interno do edge, nunca JWT ou token de serviço."""
    expected = (settings.edge_service_token or "").strip()
    if x_edge_service_token is None:
        raise _unauthorized()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Edge service token is not configured",
        )
    if not secrets.compare_digest(
        x_edge_service_token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise _unauthorized()


router = APIRouter(
    prefix="/internal/v1",
    tags=["Internal"],
    dependencies=[Depends(require_edge_token)],
)


class ApiCredentialValidateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    key: str = Field(min_length=1)


class ApiCredentialValidateResponse(BaseModel):
    credential_id: UUID4
    application_id: UUID4
    scopes: list[str]
    expires_at: datetime | None


class ApiRequestLogEntry(BaseModel):
    """Entrada de auditoria; campos desconhecidos (Authorization, body) são
    descartados e nunca persistidos."""

    model_config = ConfigDict(extra="ignore")

    credential_id: UUID4 | None = None
    application_id: UUID4 | None = None
    method: str = Field(min_length=1, max_length=10)
    path: str = Field(min_length=1)
    status_code: int = Field(ge=100, le=599)
    latency_ms: int = Field(ge=0)
    client_ip: str | None = None
    user_agent: str | None = None
    request_id: UUID4 | None = None

    @field_validator("method")
    @classmethod
    def _normalize_method(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("method must not be blank")
        return cleaned

    @field_validator("path")
    @classmethod
    def _strip_query(cls, value: str) -> str:
        # Defesa em profundidade: path de auditoria nunca guarda query string.
        cleaned = value.split("?", 1)[0].strip()
        if not cleaned:
            raise ValueError("path must not be blank")
        return cleaned

    @field_validator("client_ip")
    @classmethod
    def _normalize_client_ip(cls, value: str | None) -> str | None:
        # IP malformado não invalida a entrada inteira: grava NULL.
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            return str(ipaddress.ip_address(cleaned))
        except ValueError:
            return None

    @field_validator("user_agent")
    @classmethod
    def _truncate_user_agent(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value[:MAX_USER_AGENT_LENGTH]


class ApiRequestLogIngestResponse(BaseModel):
    ingested: int
    skipped: int


def get_api_credential_service() -> ApiCredentialService:
    return ApiCredentialService()


@router.post(
    "/api-credentials/validate",
    response_model=ApiCredentialValidateResponse,
)
def validate_api_credential(
    payload: ApiCredentialValidateRequest,
    db: Session = Depends(get_db),
    service: ApiCredentialService = Depends(get_api_credential_service),
) -> dict[str, object]:
    try:
        return service.validate(payload.key, session=db)
    except InvalidApiKeyError as exc:
        # Chave inválida/revogada/expirada: resposta genérica, nunca logar key.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_API_KEY_DETAIL,
        ) from exc
    except SQLAlchemyError as exc:
        # Falha de infraestrutura não é credencial inválida: o edge deve poder
        # distinguir indisponibilidade de chave inválida.
        logger.warning(
            "internal api credential validation unavailable: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential validation unavailable",
        ) from exc


@router.post(
    "/api-request-logs",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiRequestLogIngestResponse,
)
def ingest_api_request_logs(
    payload: list[Any],
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Ingere um lote best-effort: entradas inválidas são ignoradas.

    Uma falha de persistência de uma entrada não derruba o lote inteiro.
    """
    ingested = 0
    skipped = 0

    for raw in payload:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        try:
            entry = ApiRequestLogEntry.model_validate(raw)
        except ValidationError:
            skipped += 1
            continue

        log = ApiRequestLog(
            credential_id=entry.credential_id,
            application_id=entry.application_id,
            method=entry.method,
            path=entry.path,
            status_code=entry.status_code,
            latency_ms=entry.latency_ms,
            client_ip=entry.client_ip,
            user_agent=entry.user_agent,
            request_id=entry.request_id,
        )
        try:
            db.add(log)
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            logger.warning(
                "internal api request log ingest failed: %s",
                type(exc).__name__,
            )
            skipped += 1
            continue
        ingested += 1

    return {"ingested": ingested, "skipped": skipped}
