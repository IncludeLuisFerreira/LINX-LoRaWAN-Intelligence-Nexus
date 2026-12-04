from typing import Any

from fastapi import Depends, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from linx_shared.auth import InvalidAccessToken, decode_access_token

from controle_api.config import settings

AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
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
