from fastapi import Depends, FastAPI, Response, status
from linx_shared.db.base import get_db
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from controle_api.config import settings


def create_app() -> FastAPI:
    expose_docs = settings.environment != "production"
    application = FastAPI(
        title="LINX Control Plane API",
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )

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

    return application


app = create_app()
