import os
import secrets
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel

SERVICE_TOKEN_HEADER = "X-Service-Token"


class InfoResponse(BaseModel):
    """Dados públicos do tenant; segredos nunca são expostos."""

    app_id: str
    mqtt_topic: str
    db_password_configured: bool


def create_app() -> FastAPI:
    """Monta o app mínimo usado para validar o provisionamento Docker.

    O `/health` fica público para o healthcheck do container. O `/info`
    exige o token exclusivo da aplicação (`APP_SERVICE_TOKEN`), derivado do
    `app_id` pelo provisioner. Como cada container recebe apenas o próprio
    token, uma credencial da aplicação A nunca autentica a aplicação B; o
    token não abre o plano de controle.
    """
    app = FastAPI(
        title="LINX Tenant App",
        description="Container mínimo provisionado por aplicação.",
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "app_id": os.getenv("APP_ID", ""),
        }

    @app.get("/info", response_model=InfoResponse)
    def info(
        x_service_token: str | None = Header(
            default=None,
            alias=SERVICE_TOKEN_HEADER,
        ),
    ) -> InfoResponse:
        expected = os.getenv("APP_SERVICE_TOKEN", "")
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="APP_SERVICE_TOKEN is not configured",
            )

        provided = x_service_token or ""
        valid = secrets.compare_digest(provided, expected)
        previous = os.getenv("APP_SERVICE_TOKEN_PREVIOUS", "")
        if not valid and previous:
            grace_raw = os.getenv("APP_SERVICE_TOKEN_GRACE_UNTIL", "")
            grace_valid = False
            if grace_raw:
                try:
                    grace_until = datetime.fromisoformat(
                        grace_raw.replace("Z", "+00:00")
                    )
                    if grace_until.tzinfo is None:
                        grace_until = grace_until.replace(
                            tzinfo=timezone.utc
                        )
                    grace_valid = datetime.now(timezone.utc) < grace_until
                except ValueError:
                    grace_valid = False
            if grace_valid:
                valid = secrets.compare_digest(provided, previous)
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid application token",
            )

        return InfoResponse(
            app_id=os.getenv("APP_ID", ""),
            mqtt_topic=os.getenv("MQTT_TOPIC", ""),
            db_password_configured=bool(os.getenv("DB_PASSWORD")),
        )

    return app


app = create_app()
