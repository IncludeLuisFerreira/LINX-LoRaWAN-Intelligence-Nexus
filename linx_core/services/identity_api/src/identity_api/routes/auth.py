import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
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
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.security import (
    ACCESS_TOKEN_TTL,
    DUMMY_PASSWORD_HASH,
    REFRESH_TOKEN_TTL,
    WS_TICKET_TTL,
    create_access_token,
    create_refresh_token,
    create_ws_ticket,
    require_user,
    verify_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
INVALID_CREDENTIALS = "Invalid email or password"
AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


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
    return user


def _issue_session(user: User, response: Response) -> TokenResponse:
    """Emite access token e define o refresh token em cookie httpOnly."""
    access_token = create_access_token(user)
    refresh_token = create_refresh_token(user)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        httponly=True,
        secure=identity_settings.environment.strip().lower() == "production",
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
    )
    logger.info("auth.login_succeeded user_id=%s", user.id)
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={401: {"description": "Invalid credentials"}},
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = _authenticate(payload.email, payload.password, db)
    return _issue_session(user, response)


@router.post(
    "/token",
    response_model=TokenResponse,
    responses={401: {"description": "Invalid credentials"}},
)
def token(
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = _authenticate(form.username, form.password, db)
    return _issue_session(user, response)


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
