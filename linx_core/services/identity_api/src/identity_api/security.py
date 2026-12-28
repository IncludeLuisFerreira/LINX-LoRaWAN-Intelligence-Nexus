import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import (
    Argon2Error,
    InvalidHashError,
    UnsupportedParametersError,
)
from cryptography.hazmat.primitives import serialization
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)

# Fonte de verdade do segredo. `create_app()` lê identity_settings.environment,
# enquanto esta dependência lê settings.service_token: são instâncias distintas
# (IdentitySettings herda de Settings), mas ambas resolvem do mesmo ambiente.
# Ao mudar a origem do token, ajuste as duas pontas.
from linx_shared.auth_revocation import (
    claim_version,
    read_version,
    record_auth_metric,
    sid_revoked_key,
    tenant_version_key,
)
from linx_shared.core.config import settings
from linx_shared.db.base import get_db
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.redis_client import get_redis

logger = logging.getLogger(__name__)

SERVICE_TOKEN_HEADER = "X-Service-Token"
JWT_ALGORITHM = "RS256"
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=7)
JWT_ISSUER = "linx-identity-api"
ACCESS_TOKEN_AUDIENCE = "linx-platform"
REFRESH_TOKEN_AUDIENCE = "linx-identity-api"
WS_TICKET_AUDIENCE = "linx-telemetry"
REQUIRED_TOKEN_CLAIMS = ["exp", "sub", "type", "iss", "aud"]
ADMIN_PERMISSIONS = [
    "user:read",
    "user:create",
    "user:update",
    "user:delete",
    "device:read",
    "device:create",
    "device:update",
    "device:delete",
    "downlink:create",
]
WS_TICKET_TYPE = "ws"
WS_TICKET_TTL = timedelta(minutes=1)
WEBSITE_SESSION_TYPE = "website"
WEBSITE_SESSION_AUDIENCE = "linx-website"
WEBSITE_SESSION_TTL = timedelta(days=7)
COGNITO_EXCHANGE_TYPE = "cognito_exchange"
COGNITO_EXCHANGE_AUDIENCE = "linx-cognito-exchange"
COGNITO_EXCHANGE_TTL = timedelta(minutes=2)
MIN_SERVICE_TOKEN_LENGTH = 32
PLACEHOLDER_SERVICE_TOKENS = frozenset(
    {"changeme", "change-me", "change-me-in-production"}
)
AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
BEARER_SCHEME = "bearer"
bearer_scheme = HTTPBearer(auto_error=False)


def _derive_public_key(private_key_pem: str) -> str:
    key = serialization.load_pem_private_key(
        private_key_pem.encode("utf-8"), password=None
    )
    return (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )


JWT_PUBLIC_KEY = _derive_public_key(identity_settings.jwt_private_key)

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


def password_needs_rehash(password_hash: str) -> bool:
    """True quando o hash usa parâmetros diferentes do hasher atual."""
    return password_hasher.check_needs_rehash(password_hash)


def _encode_token(claims: dict, ttl: timedelta, audience: str) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {
            **claims,
            "iss": JWT_ISSUER,
            "aud": audience,
            "iat": now,
            "exp": now + int(ttl.total_seconds()),
        },
        identity_settings.jwt_private_key,
        algorithm=JWT_ALGORITHM,
    )


def _permissions_for_user(user: User, db: Session | None) -> list[str]:
    """Deriva as permissões da claim ``permissions`` do access token.

    Admin global recebe o conjunto administrativo. Usuários comuns recebem
    permissões por tenant a partir de ``tenant_user``; sem ``db`` (ex.: testes
    unitários) não há como consultar vínculos e a lista fica vazia.
    """
    if user.is_admin:
        return list(ADMIN_PERMISSIONS)
    if db is None:
        return []

    memberships = db.scalars(
        select(TenantUser).where(TenantUser.user_id == user.id)
    ).all()
    permissions: set[str] = set()
    for membership in memberships:
        tenant_id = membership.tenant_id
        permissions.add(f"tenant:{tenant_id}:read")
        if membership.is_admin:
            permissions.add(f"tenant:{tenant_id}:admin")
        if membership.is_device_admin:
            permissions.add(f"device:{tenant_id}:create")
        if membership.is_admin or membership.is_device_admin:
            # Claim global: a rota que a consome deve combinar com
            # ensure_tenant_access para escopar o device ao tenant.
            permissions.add("downlink:create")
    if memberships:
        # Claim global usada pela UI para liberar a tela de devices. A
        # autorização real continua sendo por tenant em ensure_tenant_access;
        # não há vínculo implícito com devices de tenants sem membership.
        permissions.add("device:read")
    return sorted(permissions)


def _tenant_versions(
    user: User,
    db: Session | None,
    redis: Redis | None,
) -> dict[str, int]:
    """Snapshot das versões de vínculo para a claim ``tenant_ver``."""
    if db is None:
        return {}
    memberships = db.scalars(
        select(TenantUser).where(TenantUser.user_id == user.id)
    ).all()
    versions: dict[str, int] = {}
    for membership in memberships:
        tenant_key = str(membership.tenant_id)
        versions[tenant_key] = (
            read_version(
                redis,
                tenant_version_key(str(user.id), tenant_key),
            )
            if redis is not None
            else 0
        )
    return versions


def create_access_token(
    user: User,
    db: Session | None = None,
    *,
    sid: str | None = None,
    redis: Redis | None = None,
) -> str:
    claims: dict[str, Any] = {
        "sub": str(user.id),
        "email": user.email,
        "is_admin": user.is_admin,
        "type": ACCESS_TOKEN_TYPE,
        "ver": int(getattr(user, "token_version", 0) or 0),
        "tenant_ver": _tenant_versions(user, db, redis),
        "permissions": _permissions_for_user(user, db),
    }
    if sid:
        claims["sid"] = sid
    return _encode_token(claims, ACCESS_TOKEN_TTL, ACCESS_TOKEN_AUDIENCE)


def create_refresh_token(user: User, *, sid: str | None = None) -> str:
    claims: dict[str, Any] = {
        "sub": str(user.id),
        "type": REFRESH_TOKEN_TYPE,
        "jti": str(uuid4()),
        "ver": int(getattr(user, "token_version", 0) or 0),
    }
    if sid:
        claims["sid"] = sid
    return _encode_token(claims, REFRESH_TOKEN_TTL, REFRESH_TOKEN_AUDIENCE)


def create_ws_ticket(user: User, app_id: str) -> str:
    """Emite ticket efêmero, vinculado ao usuário e ao app_id."""
    return _encode_token(
        {
            "sub": str(user.id),
            "type": WS_TICKET_TYPE,
            "app_id": app_id,
            "jti": str(uuid4()),
        },
        WS_TICKET_TTL,
        WS_TICKET_AUDIENCE,
    )


def create_website_session(
    user: User,
    tenant_id: UUID | None = None,
    name: str | None = None,
) -> str:
    """Sessão do site institucional (cookie httpOnly linx_session)."""
    return _encode_token(
        {
            "sub": str(user.id),
            "email": user.email,
            "name": name,
            "type": WEBSITE_SESSION_TYPE,
            "tenant_id": str(tenant_id) if tenant_id else None,
        },
        WEBSITE_SESSION_TTL,
        WEBSITE_SESSION_AUDIENCE,
    )


def decode_website_session(token: str) -> dict[str, Any]:
    """Valida o JWT da sessão do site e devolve as claims."""
    try:
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=WEBSITE_SESSION_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise ValueError("invalid website session") from exc

    if claims.get("type") != WEBSITE_SESSION_TYPE:
        raise ValueError("invalid website session")
    return claims


def create_cognito_exchange_token(
    user: User,
    tenant_id: UUID | None = None,
) -> str:
    """Código de curta duração para a SPA trocar por um JWT próprio."""
    return _encode_token(
        {
            "sub": str(user.id),
            "type": COGNITO_EXCHANGE_TYPE,
            "tenant_id": str(tenant_id) if tenant_id else None,
            "jti": str(uuid4()),
        },
        COGNITO_EXCHANGE_TTL,
        COGNITO_EXCHANGE_AUDIENCE,
    )


def decode_cognito_exchange_token(token: str) -> tuple[UUID, str]:
    """Valida o código de troca e devolve o usuário e o `jti`."""
    try:
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=COGNITO_EXCHANGE_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise ValueError("invalid cognito exchange token") from exc

    if claims.get("type") != COGNITO_EXCHANGE_TYPE:
        raise ValueError("invalid cognito exchange token")

    subject = claims.get("sub")
    jti = claims.get("jti")
    if not isinstance(subject, str) or not isinstance(jti, str) or not jti:
        raise ValueError("invalid cognito exchange token")
    try:
        return UUID(subject), jti
    except ValueError as exc:
        raise ValueError("invalid cognito exchange token") from exc


def _configured_service_token() -> str:
    """Devolve o token de serviço normalizado (sem whitespace de env)."""
    return (settings.service_token or "").strip()


def decode_refresh_claims(token: str) -> dict[str, Any]:
    """Valida um refresh token RS256 e devolve as claims completas."""
    try:
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=REFRESH_TOKEN_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
    except jwt.InvalidTokenError as exc:
        raise ValueError("invalid refresh token") from exc

    if claims.get("type") != REFRESH_TOKEN_TYPE:
        raise ValueError("invalid refresh token")

    subject = claims.get("sub")
    jti = claims.get("jti")
    if not isinstance(subject, str) or not isinstance(jti, str) or not jti:
        raise ValueError("invalid refresh token")
    try:
        UUID(subject)
    except ValueError as exc:
        raise ValueError("invalid refresh token") from exc
    return claims


def decode_refresh_token(token: str) -> tuple[UUID, str]:
    """Valida um refresh token RS256 e devolve o sujeito e o `jti`."""
    claims = decode_refresh_claims(token)
    return UUID(claims["sub"]), claims["jti"]


def validate_service_token(token: str) -> None:
    """Rejeita tokens fracos ou placeholders conhecidos.

    Falha com RuntimeError para ser chamado no startup da aplicação.
    """
    token = token.strip()
    if not token:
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
    token = _configured_service_token()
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
    expected = _configured_service_token()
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


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """Valida assinatura/expiração e exige a claim ``type=access``."""
    try:
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=ACCESS_TOKEN_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise _unauthorized() from exc

    if claims.get("type") != ACCESS_TOKEN_TYPE:
        raise _unauthorized()
    return claims


def _user_from_claims(claims: dict[str, Any], db: Session) -> User:
    raw_sub = claims.get("sub")
    if not isinstance(raw_sub, str):
        raise _unauthorized()
    try:
        user_id = UUID(raw_sub)
    except ValueError as exc:
        raise _unauthorized() from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized()
    if claim_version(claims) != int(getattr(user, "token_version", 0) or 0):
        record_auth_metric("auth.token_version_rejected")
        raise _unauthorized()
    return user


def _ensure_sid_not_revoked(claims: dict[str, Any], redis: Redis) -> None:
    raw_sid = claims.get("sid")
    if not isinstance(raw_sid, str) or not raw_sid:
        return
    try:
        revoked = redis.exists(sid_revoked_key(raw_sid))
    except RedisError as exc:
        if identity_settings.auth_revocation_fail_open:
            record_auth_metric("auth.revocation_fail_open", reason="sid_check")
            logger.warning(
                "auth.revocation_fail_open reason=sid_check error=%s",
                type(exc).__name__,
            )
            return
        logger.error("auth.revocation_unavailable reason=sid_check")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.revocation_unavailable",
        ) from exc
    if revoked:
        record_auth_metric("auth.sid_rejected")
        raise _unauthorized()


def get_current_principal(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> User | None:
    """Autentica access JWT de usuário ou token de serviço interno.

    O Bearer JWT tem precedência quando presente; o token de serviço fica
    restrito a chamadas internas sem Authorization. Retorna ``None`` para
    chamadas autenticadas por token de serviço e o ``User`` para JWTs de
    usuário. Requisição sem credencial válida recebe 401; token de serviço não
    configurado recebe 503 (fail closed).
    """
    expected = _configured_service_token()

    if credentials is not None and credentials.scheme.lower() == BEARER_SCHEME:
        claims = decode_access_token(credentials.credentials)
        _ensure_sid_not_revoked(claims, redis)
        return _user_from_claims(claims, db)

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


def require_admin(
    principal: User | None = Depends(get_current_principal),
) -> User | None:
    """Exige admin para JWT de usuário; token de serviço interno passa."""
    if principal is None:
        return None
    if not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return principal


def require_user(
    principal: User | None = Depends(get_current_principal),
) -> User:
    """Exige JWT de usuário; token de serviço não emite ticket de browser."""
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User authentication required",
        )
    return principal
