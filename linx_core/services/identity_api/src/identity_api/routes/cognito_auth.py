"""Rotas de autenticação do site institucional via Amazon Cognito."""

from __future__ import annotations

import logging
import secrets
from urllib.parse import quote, urlparse
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import RedirectResponse
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import ensure_uuid_v4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from identity_api import cognito
from identity_api.chirpstack_client import ChirpStackClient
from identity_api.config import settings
from identity_api.dependencies import get_chirpstack_client
from identity_api.routes.auth import TokenResponse, _issue_session
from identity_api.security import (
    WEBSITE_SESSION_TTL,
    create_cognito_exchange_token,
    create_website_session,
    decode_cognito_exchange_token,
    decode_website_session,
    hash_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["Cognito"])
exchange_router = APIRouter(prefix="/api/v1/auth", tags=["Cognito"])

SESSION_COOKIE = "linx_session"
STATE_COOKIE = "linx_oauth_state"
NONCE_COOKIE = "linx_oauth_nonce"
VERIFIER_COOKIE = "linx_oauth_verifier"
MODE_COOKIE = "linx_oauth_mode"
REDIRECT_COOKIE = "linx_oauth_redirect_to"
TRANSIENT_MAX_AGE = 600
COOKIE_PATH = "/api/auth"


class CognitoExchangeRequest(BaseModel):
    code: str


def _require_cognito() -> None:
    try:
        cognito.ensure_configured()
    except cognito.CognitoConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cognito is not configured",
        ) from exc


def _cookie_secure() -> bool:
    return settings.cookie_secure


def _set_transient(response: Response, name: str, value: str) -> None:
    response.set_cookie(
        name,
        value,
        max_age=TRANSIENT_MAX_AGE,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        path=COOKIE_PATH,
    )


def _clear_transient(response: Response) -> None:
    for name in (
        STATE_COOKIE,
        NONCE_COOKIE,
        VERIFIER_COOKIE,
        MODE_COOKIE,
        REDIRECT_COOKIE,
    ):
        response.delete_cookie(name, path=COOKIE_PATH)


def _allowed_redirect(value: str | None, default: str) -> str:
    target = (value or "").strip()
    if not target:
        return default
    if target.startswith("/") and not target.startswith("//"):
        return target

    parsed = urlparse(target)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if (
        parsed.scheme in {"http", "https"}
        and origin in settings.allowed_origins_list
    ):
        return target
    return default


def _find_user(db: Session, email: str) -> User | None:
    return db.scalars(
        select(User).where(func.lower(User.email) == email.lower())
    ).first()


def _find_tenant(db: Session, user: User) -> Tenant | None:
    return db.scalars(
        select(Tenant)
        .join(TenantUser, TenantUser.tenant_id == Tenant.id)
        .where(TenantUser.user_id == user.id)
        .order_by(Tenant.created_at, Tenant.id)
    ).first()


def _resolve_identity(
    db: Session,
    claims: dict,
    chirpstack: ChirpStackClient,
) -> tuple[User, Tenant | None]:
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cognito não retornou um e-mail válido.",
        )

    user = _find_user(db, email)
    if user is None:
        user = User(
            email=email,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            email_verified=True,
            note="cognito",
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            user = _find_user(db, email)
            if user is None:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Não foi possível criar o usuário.",
                ) from None

    tenant = _find_tenant(db, user)
    if tenant is None:
        local_part = email.split("@", 1)[0]
        name = f"Workspace {local_part}"[:100]
        try:
            tenant_id = ensure_uuid_v4(
                chirpstack.create_tenant(
                    name,
                    "Tenant criado automaticamente no cadastro Cognito",
                )
            )
        except (ExternalServiceError, ValueError) as exc:
            db.rollback()
            logger.exception("cognito.tenant_create_failed email=%s", email)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Não foi possível criar o tenant no ChirpStack.",
            ) from exc

        tenant = Tenant(
            id=tenant_id,
            name=name,
            description="Tenant criado automaticamente no cadastro Cognito",
        )
        db.add(tenant)
        db.add(
            TenantUser(
                tenant_id=tenant.id,
                user_id=user.id,
                is_admin=True,
            )
        )

    db.commit()
    db.refresh(user)
    if tenant is not None:
        db.refresh(tenant)
    return user, tenant


@router.get("/login")
def login(
    signup: int = 0,
    mode: str = "site",
    redirect_to: str | None = None,
):
    _require_cognito()
    if mode not in {"site", "platform"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Modo de login inválido.",
        )

    pkce = cognito.new_pkce()
    response = RedirectResponse(
        cognito.authorize_url(
            state=pkce.state,
            nonce=pkce.nonce,
            challenge=pkce.challenge,
            signup=bool(signup),
        ),
        status_code=status.HTTP_302_FOUND,
    )
    _set_transient(response, STATE_COOKIE, pkce.state)
    _set_transient(response, NONCE_COOKIE, pkce.nonce)
    _set_transient(response, VERIFIER_COOKIE, pkce.verifier)
    _set_transient(response, MODE_COOKIE, mode)
    if redirect_to:
        _set_transient(response, REDIRECT_COOKIE, redirect_to)
    return response


@router.get("/callback")
def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
):
    expected_state = request.cookies.get(STATE_COOKIE)
    nonce = request.cookies.get(NONCE_COOKIE)
    verifier = request.cookies.get(VERIFIER_COOKIE)
    mode = request.cookies.get(MODE_COOKIE) or "site"
    redirect_to = request.cookies.get(REDIRECT_COOKIE)

    if error:
        logger.warning("cognito.callback_error error=%s", error)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_description or "Login cancelado no Cognito.",
        )
    if (
        not code
        or not state
        or not expected_state
        or state != expected_state
        or not nonce
        or not verifier
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Requisição de callback inválida.",
        )

    try:
        tokens = cognito.exchange_code(code, verifier)
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            raise cognito.CognitoAuthError("id_token ausente")
        claims = cognito.verify_id_token(id_token, nonce)
    except cognito.CognitoAuthError as exc:
        logger.exception("cognito.callback_failed")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Não foi possível validar o login Cognito.",
        ) from exc

    user, tenant = _resolve_identity(db, claims, chirpstack)
    name = claims.get("name")
    if not isinstance(name, str) or not name:
        name = user.email.split("@", 1)[0]

    session = create_website_session(
        user,
        tenant.id if tenant is not None else None,
        name=name,
    )
    target = (
        _platform_redirect(redirect_to, user, tenant)
        if mode == "platform"
        else _allowed_redirect(redirect_to, settings.post_login_redirect)
    )
    response = RedirectResponse(target, status_code=status.HTTP_302_FOUND)
    _clear_transient(response)
    response.set_cookie(
        SESSION_COOKIE,
        session,
        max_age=int(WEBSITE_SESSION_TTL.total_seconds()),
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        path="/",
    )
    return response


def _platform_redirect(
    redirect_to: str | None,
    user: User,
    tenant: Tenant | None,
) -> str:
    target = _allowed_redirect(redirect_to, "")
    if not target:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_to inválido para a plataforma.",
        )
    parsed = urlparse(target)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_to inválido para a plataforma.",
        )
    code = create_cognito_exchange_token(
        user,
        tenant.id if tenant is not None else None,
    )
    separator = "&" if "?" in target else "?"
    return f"{target}{separator}code={quote(code)}"


@router.get("/me")
def me(
    request: Request,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Não autenticado.",
        )
    try:
        claims = decode_website_session(token)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessão inválida.",
        ) from exc

    try:
        user_id = UUID(str(claims["sub"]))
    except (KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessão inválida.",
        ) from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessão inválida.",
        )

    tenant = None
    raw_tenant = claims.get("tenant_id")
    if isinstance(raw_tenant, str):
        try:
            tenant = db.get(Tenant, UUID(raw_tenant))
        except ValueError:
            tenant = None

    return {
        "user": {
            "sub": str(user.id),
            "email": user.email,
            "name": claims.get("name") or user.email.split("@", 1)[0],
        },
        "tenant": (
            {"id": str(tenant.id), "name": tenant.name}
            if tenant is not None
            else None
        ),
    }


@router.post("/logout")
def logout():
    response = RedirectResponse(
        settings.site_url,
        status_code=status.HTTP_302_FOUND,
    )
    response.delete_cookie(SESSION_COOKIE, path="/")
    if settings.cognito_enabled:
        response.headers["Location"] = cognito.logout_url(settings.site_url)
    return response


@exchange_router.post("/cognito/exchange", response_model=TokenResponse)
def exchange_cognito_code(
    payload: CognitoExchangeRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    try:
        user_id = decode_cognito_exchange_token(payload.code)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Código de login inválido ou expirado.",
        ) from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuário inválido.",
        )
    return _issue_session(user, response, db)
