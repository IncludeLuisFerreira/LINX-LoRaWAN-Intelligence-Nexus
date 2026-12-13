import logging
from typing import Annotated, NoReturn, cast

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.security import OAuth2PasswordRequestForm
from linx_shared.db.base import get_db
from linx_shared.models.user import User
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
)
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.rate_limit import limiter
from identity_api.redis_client import get_redis
from identity_api.security import (
    ACCESS_TOKEN_TTL,
    DUMMY_PASSWORD_HASH,
    REFRESH_TOKEN_TTL,
    WS_TICKET_TTL,
    create_access_token,
    create_refresh_token,
    create_ws_ticket,
    decode_refresh_token,
    hash_password,
    password_needs_rehash,
    require_user,
    verify_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
REFRESH_REVOKED_KEY_PREFIX = "refresh:revoked"
INVALID_CREDENTIALS = "Invalid email or password"
INVALID_REFRESH_TOKEN = "Invalid refresh token"
CSRF_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "XMLHttpRequest"
CSRF_REJECTED = "Missing or invalid anti-CSRF header"
AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
# O header é opcional na assinatura para responder 403 (e não 422) quando
# ausente; no contrato OpenAPI ele é documentado como obrigatório.
CSRF_OPENAPI_PARAMETER = {
    "name": CSRF_HEADER,
    "in": "header",
    "required": True,
    "description": (
        "Header anti-CSRF obrigatório; deve ser igual a "
        f"`{CSRF_HEADER_VALUE}`."
    ),
    "schema": {"type": "string"},
}


@limiter.shared_limit(identity_settings.rate_limit_login, scope="auth_login")
def login_rate_limit(request: Request, response: Response) -> None:
    """Consome o limite de login antes da validação do corpo.

    O FastAPI resolve dependências antes de validar o body; por isso uma
    tentativa malformada (422) também conta. O `response` é exigido pelo
    slowapi para injetar os headers `X-RateLimit-*`; ele não entra no
    contrato OpenAPI.
    """
    return None


class LoginRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr
    # Senha é significativa: não herda o strip do model_config.
    password: Annotated[str, StringConstraints(strip_whitespace=False)] = (
        Field(min_length=1, max_length=128)
    )


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class WsTicketRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    app_id: str = Field(min_length=1, max_length=128)


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in: int


def _rehash_password_if_unchanged(
    db: Session, user: User, new_password_hash: str
) -> bool:
    """Regrava o hash somente se ninguém alterou a senha nesse meio-tempo."""
    old_password_hash = user.password_hash
    result = db.execute(
        update(User)
        .where(
            User.id == user.id,
            User.password_hash == old_password_hash,
        )
        .values(password_hash=new_password_hash)
    )
    if cast(CursorResult, result).rowcount != 1:
        return False
    db.commit()
    return True


def _authenticate(email: str, password: str, db: Session) -> User:
    """Valida e-mail/senha e devolve o usuário ativo ou levanta 401."""
    normalized = email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == normalized))
    candidate = password if len(password) <= 128 else ""
    valid = verify_password(
        candidate,
        user.password_hash if user else DUMMY_PASSWORD_HASH,
    )
    if user is None or not valid or not user.is_active:
        logger.info("auth.login_failed")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS,
            headers=AUTH_HEADERS,
        )
    if password_needs_rehash(user.password_hash):
        new_password_hash = hash_password(candidate)
        rehashed = _rehash_password_if_unchanged(db, user, new_password_hash)
        logger.info(
            "auth.password_rehashed user_id=%s updated=%s",
            user.id,
            rehashed,
        )
    return user


def _token_response(
    user: User, response: Response, db: Session
) -> TokenResponse:
    """Monta o contrato de token e aplica os headers de cache."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(
        access_token=create_access_token(user, db),
        token_type="bearer",
        expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
    )


def _require_csrf_header(value: str | None) -> None:
    """Exige o header anti-CSRF customizado em rotas que usam cookie.

    Formulários HTML cross-site não conseguem definir headers customizados,
    então a presença do header prova que a requisição partiu de JS da mesma
    origem (ou de um cliente que escolheu cooperar).
    """
    if value != CSRF_HEADER_VALUE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=CSRF_REJECTED,
        )


def _issue_session(
    user: User, response: Response, db: Session
) -> TokenResponse:
    """Emite access token e define o refresh token em cookie httpOnly."""
    token_response = _token_response(user, response, db)
    is_production = (
        identity_settings.environment.strip().lower() == "production"
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=create_refresh_token(user),
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        httponly=True,
        # `Secure` vem da origem canônica (`site_url` https), não do nome do
        # ambiente: em dev/test o frontend usa http e o browser descartaria o
        # cookie. SameSite=Strict só em produção; em dev/test a API (:8000) e
        # o Vite (:5173) são origens distintas.
        secure=identity_settings.cookie_secure,
        samesite="strict" if is_production else "lax",
        path=REFRESH_COOKIE_PATH,
    )
    logger.info("auth.login_succeeded user_id=%s", user.id)
    return token_response


def _refresh_unauthorized() -> NoReturn:
    """Responde 401 uniforme para qualquer refresh inválido."""
    logger.info("auth.refresh_failed")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=INVALID_REFRESH_TOKEN,
        headers=AUTH_HEADERS,
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid credentials"},
        429: {"description": "Too many login attempts"},
    },
    dependencies=[Depends(login_rate_limit)],
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = _authenticate(payload.email, payload.password, db)
    return _issue_session(user, response, db)


@router.post(
    "/token",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid credentials"},
        403: {"description": "Missing or invalid anti-CSRF header"},
        429: {"description": "Too many login attempts"},
    },
    dependencies=[Depends(login_rate_limit)],
    openapi_extra={"parameters": [CSRF_OPENAPI_PARAMETER]},
)
def token(
    response: Response,
    x_requested_with: Annotated[
        str | None, Header(alias=CSRF_HEADER, include_in_schema=False)
    ] = None,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    _require_csrf_header(x_requested_with)
    user = _authenticate(form.username, form.password, db)
    return _issue_session(user, response, db)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid refresh token"},
        403: {"description": "Missing or invalid anti-CSRF header"},
    },
    openapi_extra={"parameters": [CSRF_OPENAPI_PARAMETER]},
)
def refresh(
    response: Response,
    x_requested_with: Annotated[
        str | None, Header(alias=CSRF_HEADER, include_in_schema=False)
    ] = None,
    refresh_token: Annotated[str | None, Cookie()] = None,
    redis: Redis = Depends(get_redis),
    db: Session = Depends(get_db),
) -> TokenResponse:
    _require_csrf_header(x_requested_with)

    if not refresh_token:
        _refresh_unauthorized()

    try:
        user_id, jti = decode_refresh_token(refresh_token)
    except ValueError:
        _refresh_unauthorized()

    try:
        revoked = redis.exists(f"{REFRESH_REVOKED_KEY_PREFIX}:{jti}")
    except RedisError:
        # Política fail-open (Q5): sem Redis, não derruba o refresh; o cookie
        # httpOnly continua sendo o controle primário da sessão.
        logger.info("auth.refresh_revocation_check_failed")
        revoked = False
    if revoked:
        logger.info("auth.refresh_revoked")
        _refresh_unauthorized()

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        _refresh_unauthorized()

    token_response = _token_response(user, response, db)
    logger.info("auth.refresh_succeeded user_id=%s", user.id)
    return token_response


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        204: {"description": "Refresh cookie cleared"},
        403: {"description": "Missing or invalid anti-CSRF header"},
    },
    openapi_extra={"parameters": [CSRF_OPENAPI_PARAMETER]},
)
def logout(
    response: Response,
    x_requested_with: Annotated[
        str | None, Header(alias=CSRF_HEADER, include_in_schema=False)
    ] = None,
    refresh_token: Annotated[str | None, Cookie()] = None,
    redis: Redis = Depends(get_redis),
) -> None:
    """Revoga o refresh token e apaga o cookie httpOnly.

    A revogação é best-effort: a limpeza do cookie continua sendo o controle
    primário e o logout é idempotente (`204` mesmo sem cookie ou com token
    inválido/expirado). O header anti-CSRF impede que um formulário cross-site
    force o logout.
    """
    _require_csrf_header(x_requested_with)

    if refresh_token:
        try:
            _, jti = decode_refresh_token(refresh_token)
        except ValueError:
            jti = None
        if jti:
            try:
                redis.setex(
                    f"{REFRESH_REVOKED_KEY_PREFIX}:{jti}",
                    int(REFRESH_TOKEN_TTL.total_seconds()),
                    "1",
                )
            except RedisError:
                logger.info("auth.logout_revocation_failed")
            else:
                logger.info("auth.logout_revoked jti=%s", jti)
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
    )


@router.post(
    "/ws-ticket",
    response_model=WsTicketResponse,
    responses={
        401: {"description": "Missing or invalid access token"},
        403: {"description": "User authentication required"},
    },
)
def ws_ticket(
    payload: WsTicketRequest,
    response: Response,
    user: User = Depends(require_user),
) -> WsTicketResponse:
    """Emite ticket efêmero para o browser abrir o WebSocket de telemetria."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return WsTicketResponse(
        ticket=create_ws_ticket(user, payload.app_id),
        expires_in=int(WS_TICKET_TTL.total_seconds()),
    )
