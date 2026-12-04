from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException

from controle_api.auth import require_access_token


def _request(token: str):
    from fastapi.security import HTTPAuthorizationCredentials

    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_valid_access_token_returns_claims(jwt_private_key):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    assert require_access_token(_request(token))["type"] == "access"


def test_missing_credentials_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(None)
    assert exc.value.status_code == 401


def test_invalid_token_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(_request("not-a-jwt"))
    assert exc.value.status_code == 401
