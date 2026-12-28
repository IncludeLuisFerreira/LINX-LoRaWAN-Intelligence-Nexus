import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from linx_shared.auth import InvalidAccessToken, decode_access_token
from linx_shared.core.config import require_secret
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.security.secrets import (
    INGEST_TOKEN_PREFIX,
    parse_api_key_prefix,
    verify_api_key,
    verify_ingest_token,
)
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.rate_limit import rate_limit
from control_api.redis_client import get_auth_redis
from control_api.revocation import validate_access_claims
from control_api.services.api_credential_service import ApiCredentialService

AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
SERVICE_TOKEN_HEADER = "X-Service-Token"
MIN_SERVICE_TOKEN_LENGTH = 32
bearer_scheme = HTTPBearer(auto_error=False)


def ensure_service_token_configured() -> None:
    """Falha o startup com SERVICE_TOKEN ausente, curto ou placeholder."""
    try:
        require_secret(
            "SERVICE_TOKEN",
            settings.service_token,
            min_length=MIN_SERVICE_TOKEN_LENGTH,
        )
    except ValueError as err:
        raise RuntimeError(str(err)) from err


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


def _validate_service_token(x_service_token: str | None) -> None:
    expected = (settings.service_token or "").strip()
    if x_service_token is None:
        raise _unauthorized()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service token is not configured",
        )
    if not secrets.compare_digest(
        x_service_token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise _unauthorized()


def require_service_token(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
) -> None:
    """Aceita apenas o token de serviço interno, nunca um JWT de usuário."""
    _validate_service_token(x_service_token)


def require_access_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    redis: Redis = Depends(get_auth_redis),
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    try:
        claims = decode_access_token(
            credentials.credentials, settings.jwt_public_key
        )
    except InvalidAccessToken as exc:
        raise _unauthorized() from exc
    validate_access_claims(claims, redis)
    return claims


def get_current_principal(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    redis: Redis = Depends(get_auth_redis),
) -> dict[str, Any] | None:
    """Autentica access JWT de usuário ou token de serviço interno.

    O JWT tem precedência quando presente. Retorna as claims do JWT ou
    ``None`` para chamadas autenticadas por token de serviço, que já foram
    validadas por outro serviço da plataforma.
    """
    if credentials is not None and credentials.scheme.lower() == "bearer":
        try:
            claims = decode_access_token(
                credentials.credentials, settings.jwt_public_key
            )
        except InvalidAccessToken as exc:
            raise _unauthorized() from exc
        validate_access_claims(claims, redis)
        return claims

    _validate_service_token(x_service_token)
    return None


def require_admin(
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> dict[str, Any] | None:
    """Exige admin global para JWT de usuário; token de serviço passa.

    O control_api não consulta a tabela de usuários: a decisão usa apenas a
    claim ``is_admin`` emitida pelo identity_api.
    """
    if principal is None:
        return None
    if principal.get("is_admin") is not True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return principal


def _is_expired(value: datetime) -> bool:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value <= datetime.now(timezone.utc)


def _extract_api_key(authorization: str | None) -> str:
    """Extrai apenas ``Bearer linx_live_...``; qualquer outro esquema é 401."""
    if not authorization:
        raise _unauthorized()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized()
    token = token.strip()
    if not token.startswith("linx_live_"):
        raise _unauthorized()
    return token


def get_external_app_credential(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApiCredential:
    """Autentica a API externa somente por chave ``linx_live_...``.

    JWT de usuário e ``X-Service-Token``/``X-Edge-Service-Token`` nunca são
    aceitos. Lookup por prefixo + ``hmac.compare_digest``; revogada/expirada
    responde ``401`` e o rate limit por ``credential_id`` é aplicado aqui.
    """
    key = _extract_api_key(authorization)
    credential = db.scalar(
        select(ApiCredential).where(
            ApiCredential.key_prefix == parse_api_key_prefix(key)
        )
    )
    if credential is None:
        raise _unauthorized()
    if not verify_api_key(
        key,
        credential.key_hash,
        settings.linx_key_pepper,
        credential.hash_version,
    ):
        raise _unauthorized()
    if credential.revoked_at is not None:
        raise _unauthorized()
    if credential.expires_at is not None and _is_expired(
        credential.expires_at
    ):
        raise _unauthorized()

    rate_limit(str(credential.id))
    try:
        ApiCredentialService().touch_last_used(credential.id, session=db)
    except Exception:  # noqa: BLE001 - atualização best-effort
        pass

    return credential


def require_external_scope(scope: str):
    """Dependency factory: exige ``scope`` na credencial da API externa."""

    def dependency(
        credential: ApiCredential = Depends(get_external_app_credential),
    ) -> ApiCredential:
        if scope not in (credential.scopes or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {scope}",
            )
        return credential

    return dependency


def _extract_ingest_token(authorization: str | None) -> str:
    """Aceita somente ``Bearer linx_ingest_...`` (nunca JWT)."""
    if not authorization:
        raise _unauthorized()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized()
    token = token.strip()
    if not token.startswith(INGEST_TOKEN_PREFIX):
        raise _unauthorized()
    return token


def get_ingest_connection(
    connection_id: UUID4,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> NetworkConnection:
    """Autentica a ingestão southbound por conexão (#376).

    Lookup por ``connection_id`` + token ``linx_ingest_...`` comparado em
    tempo constante com o ``ingest_token_hash``. JWT de usuário e
    ``X-Service-Token`` nunca são aceitos.
    """
    connection = db.get(NetworkConnection, connection_id)
    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Connection not found!",
        )

    token = _extract_ingest_token(authorization)
    if not verify_ingest_token(
        token,
        connection.ingest_token_hash,
        settings.linx_key_pepper,
    ):
        raise _unauthorized()
    if (connection.status or "").strip().lower() != "active":
        raise _unauthorized()
    return connection
