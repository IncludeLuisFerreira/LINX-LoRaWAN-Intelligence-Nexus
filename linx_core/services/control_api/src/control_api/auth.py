import secrets
from typing import Any

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from linx_shared.auth import InvalidAccessToken, decode_access_token

from control_api.config import settings

AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
SERVICE_TOKEN_HEADER = "X-Service-Token"
bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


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

    expected = (settings.service_token or "").strip()
    if x_service_token is not None:
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Service token is not configured",
            )
        if not secrets.compare_digest(
            x_service_token.encode("utf-8"), expected.encode("utf-8")
        ):
            raise _unauthorized()
        return None

    raise _unauthorized()
