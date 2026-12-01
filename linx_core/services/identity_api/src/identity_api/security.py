import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import (
    Argon2Error,
    InvalidHashError,
    UnsupportedParametersError,
)
from cryptography.hazmat.primitives import serialization
from fastapi import Header, HTTPException, status

# Fonte de verdade do segredo. `create_app()` lê identity_settings.environment,
# enquanto esta dependência lê settings.service_token: são instâncias distintas
# (IdentitySettings herda de Settings), mas ambas resolvem do mesmo ambiente.
# Ao mudar a origem do token, ajuste as duas pontas.
from linx_shared.core.config import settings
from linx_shared.models.user import User

from identity_api.config import settings as identity_settings

SERVICE_TOKEN_HEADER = "X-Service-Token"
JWT_ALGORITHM = "RS256"
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=7)
MIN_SERVICE_TOKEN_LENGTH = 32
PLACEHOLDER_SERVICE_TOKENS = frozenset(
    {"changeme", "change-me", "change-me-in-production"}
)

password_hasher = PasswordHasher()
DUMMY_PASSWORD_HASH = password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    """Gera o hash argon2id de uma senha em texto puro."""
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verifica a senha contra um hash argon2id, sem vazar erros de hash."""
    try:
        return password_hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError, UnsupportedParametersError):
        return False


def _encode_token(claims: dict, ttl: timedelta) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {**claims, "iat": now, "exp": now + int(ttl.total_seconds())},
        identity_settings.jwt_private_key,
        algorithm=JWT_ALGORITHM,
    )


def create_access_token(user: User) -> str:
    return _encode_token(
        {
            "sub": str(user.id),
            "email": user.email,
            "is_admin": user.is_admin,
            "type": ACCESS_TOKEN_TYPE,
        },
        ACCESS_TOKEN_TTL,
    )


def create_refresh_token(user: User) -> str:
    return _encode_token(
        {
            "sub": str(user.id),
            "type": REFRESH_TOKEN_TYPE,
            "jti": str(uuid4()),
        },
        REFRESH_TOKEN_TTL,
    )


@lru_cache(maxsize=1)
def _jwt_public_key() -> str:
    """Deriva e memoiza a chave pública correspondente à privada."""
    private_key = serialization.load_pem_private_key(
        identity_settings.jwt_private_key.encode("utf-8"),
        password=None,
    )
    return (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )


def decode_refresh_token(token: str) -> UUID:
    """Valida um refresh token RS256 e devolve o UUID do sujeito."""
    try:
        claims = jwt.decode(
            token,
            _jwt_public_key(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.InvalidTokenError as exc:
        raise ValueError("invalid refresh token") from exc

    if claims.get("type") != REFRESH_TOKEN_TYPE:
        raise ValueError("invalid refresh token")

    subject = claims.get("sub")
    if not isinstance(subject, str):
        raise ValueError("invalid refresh token")

    try:
        return UUID(subject)
    except ValueError as exc:
        raise ValueError("invalid refresh token") from exc


def validate_service_token(token: str) -> None:
    """Rejeita tokens fracos ou placeholders conhecidos.

    Falha com RuntimeError para ser chamado no startup da aplicação.
    """
    if not token.strip():
        raise RuntimeError("SERVICE_TOKEN must not be blank.")
    if token in PLACEHOLDER_SERVICE_TOKENS:
        raise RuntimeError(
            "SERVICE_TOKEN uses a known placeholder value; "
            "set a unique random secret."
        )
    if len(token) < MIN_SERVICE_TOKEN_LENGTH:
        raise RuntimeError(
            f"SERVICE_TOKEN must be at least "
            f"{MIN_SERVICE_TOKEN_LENGTH} characters long."
        )


def ensure_service_token_configured() -> None:
    """Valida a configuração do token no startup da aplicação."""
    token = settings.service_token or ""
    if not token:
        raise RuntimeError("SERVICE_TOKEN is not configured.")
    validate_service_token(token)


def verify_service_token(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
) -> None:
    """Valida o token de serviço de ponta a ponta.

    Comparação em tempo constante para evitar timing attacks. Falha fechada:
    se o token não estiver configurado no ambiente, recusa a requisição.
    """
    expected = settings.service_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service token is not configured",
        )

    provided = x_service_token or ""
    if not secrets.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service token",
        )
