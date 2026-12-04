from typing import Any

import jwt

JWT_ALGORITHM = "RS256"
ACCESS_TOKEN_TYPE = "access"
REQUIRED_CLAIMS = ("exp", "sub", "type")


class InvalidAccessToken(ValueError):
    """Token ausente, inválido, expirado ou de tipo errado."""


def decode_access_token(token: str, public_key: str) -> dict[str, Any]:
    """Valida um access JWT RS256 e devolve as claims.

    Não consulta banco nem tabelas de usuário: a identidade é só o token.
    """
    try:
        claims = jwt.decode(
            token,
            public_key,
            algorithms=[JWT_ALGORITHM],
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError as exc:
        raise InvalidAccessToken("invalid access token") from exc

    if claims.get("type") != ACCESS_TOKEN_TYPE:
        raise InvalidAccessToken("token is not an access token")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise InvalidAccessToken("token subject is missing")
    return claims
