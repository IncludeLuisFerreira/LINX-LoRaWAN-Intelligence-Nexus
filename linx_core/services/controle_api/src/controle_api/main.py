import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Response, status
from linx_shared.db.base import get_db
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from controle_api.auth import require_access_token
from controle_api.config import settings
from controle_api.dependencies import get_rule_sync_service
from controle_api.routes.rules import router as rules_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop_event = asyncio.Event()
    task = None
    if settings.rule_sync_worker_enabled:
        service = get_rule_sync_service()
        task = asyncio.create_task(service.run_forever(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        if task is not None:
            await task


def create_app() -> FastAPI:
    configure_logging("controle-api", fallback_to_text=True)
    expose_docs = settings.environment != "production"
    application = FastAPI(
        title="LINX Control Plane API",
        lifespan=lifespan,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    install_request_id_middleware(application)

    @application.get("/health")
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

    application.include_router(
        rules_router,
        dependencies=[Depends(require_access_token)],
    )

    return application


app = create_app()
