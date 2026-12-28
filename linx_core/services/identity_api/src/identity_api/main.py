from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from linx_shared.auth_revocation import verify_redis_noeviction_policy
from linx_shared.db.base import get_db
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.rate_limit import (
    IdentityRateLimitMiddleware,
    RateLimitUnavailable,
    limiter,
)
from identity_api.redis_client import close_redis, get_redis
from identity_api.routes.auth import router as auth_router
from identity_api.routes.auth0_auth import router as auth0_auth_router
from identity_api.routes.cognito_auth import (
    exchange_router as cognito_exchange_router,
)
from identity_api.routes.cognito_auth import router as cognito_auth_router
from identity_api.routes.invite import router as invite_router
from identity_api.routes.me import router as me_router
from identity_api.routes.user import router as user_router
from identity_api.security import (
    ensure_service_token_configured,
    require_admin,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    ensure_service_token_configured()
    if identity_settings.environment == "production":
        verify_redis_noeviction_policy(get_redis())
    try:
        yield
    finally:
        close_redis()


def create_app() -> FastAPI:
    """Monta a aplicação com o plano de controle autenticado.

    O Swagger/OpenAPI só é exposto fora de produção. Os routers de negócio
    aceitam access JWT de usuário ou `X-Service-Token` de chamadas internas;
    `/api/v1/user` exige admin. `/health` permanece público para os
    healthchecks internos.
    """
    configure_logging("identity-api", fallback_to_text=True)
    expose_docs = identity_settings.environment != "production"

    application = FastAPI(
        title="LINX SAAS Backend",
        lifespan=lifespan,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    install_request_id_middleware(application)
    application.state.limiter = limiter
    application.add_exception_handler(
        RateLimitExceeded,
        _rate_limit_exceeded_handler,  # type: ignore[arg-type]
    )

    def _rate_limit_unavailable(request: Request, exc: Exception):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Rate limit unavailable"},
        )

    application.add_exception_handler(
        RateLimitUnavailable,
        _rate_limit_unavailable,  # type: ignore[arg-type]
    )
    application.add_middleware(IdentityRateLimitMiddleware)

    if identity_settings.allowed_origins_list:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=identity_settings.allowed_origins_list,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Accept",
                "X-Requested-With",
            ],
        )

    admin = [Depends(require_admin)]

    @application.get("/health")
    @application.head("/health", include_in_schema=False)
    @limiter.exempt
    def health(response: Response, db: Session = Depends(get_db)) -> dict:
        try:
            db.execute(text("SELECT 1"))
            db_ok = True
        except SQLAlchemyError:
            db_ok = False

        if not db_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return {
            "status": "ok" if db_ok else "degraded",
            "db": db_ok,
        }

    # Login é público: o usuário ainda não possui access JWT.
    application.include_router(auth_router)
    # Auth0 da SPA do cliente: troca code -> access JWT próprio (#370).
    application.include_router(auth0_auth_router)
    # Cognito do site/plataforma: rotas públicas, protegidas por state/PKCE e
    # pelo cookie de sessão próprio.
    application.include_router(cognito_auth_router)
    application.include_router(cognito_exchange_router)
    application.include_router(me_router)
    application.include_router(user_router, dependencies=admin)
    application.include_router(invite_router)

    return application


app = create_app()
