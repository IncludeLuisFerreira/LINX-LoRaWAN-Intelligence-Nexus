import secrets
from typing import Any

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from linx_shared.auth import InvalidAccessToken, decode_access_token
from linx_shared.core.config import require_secret

from control_api.config import settings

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
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    try:
        return decode_access_token(
            credentials.credentials, settings.jwt_public_key
        )
    except InvalidAccessToken as exc:
        raise _unauthorized() from exc


def get_current_principal(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any] | None:
    """Autentica access JWT de usuário ou token de serviço interno.

    O JWT tem precedência quando presente. Retorna as claims do JWT ou
    ``None`` para chamadas autenticadas por token de serviço, que já foram
    validadas por outro serviço da plataforma.
    """
    if credentials is not None and credentials.scheme.lower() == "bearer":
        try:
            return decode_access_token(
                credentials.credentials, settings.jwt_public_key
            )
        except InvalidAccessToken as exc:
            raise _unauthorized() from exc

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
