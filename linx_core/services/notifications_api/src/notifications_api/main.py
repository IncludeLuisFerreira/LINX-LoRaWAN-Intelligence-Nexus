import logging
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, status
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)

from notifications_api.config import NotificationSettings, settings
from notifications_api.dispatch import notify_application
from notifications_api.schemas import NotificationRequest, NotificationResponse
from notifications_api.telegram import silence_http_client_loggers

logger = logging.getLogger(__name__)

_BEARER_PREFIX = "Bearer "


def _extract_token(authorization: str | None) -> str | None:
    if not authorization or not authorization.startswith(_BEARER_PREFIX):
        return None
    return authorization.removeprefix(_BEARER_PREFIX).strip()


def require_service_token(
    authorization: str | None = Header(default=None),
) -> None:
    """Valida o token de serviço em tempo constante."""
    provided = _extract_token(authorization) or ""
    expected = (settings.notifications_service_token or "").strip()
    if not expected or not secrets.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authorized",
        )


def _warn_unready_channels(app_settings: NotificationSettings) -> None:
    """Loga canais configurados sem credencial, sem derrubar o startup."""
    configured: set[str] = set(app_settings.notification_default_channels)
    for app_config in app_settings.notification_apps.values():
        configured.update(app_config.channels)

    if "telegram" in configured and not app_settings.telegram_bot_token:
        logger.warning(
            "canal telegram configurado sem TELEGRAM_BOT_TOKEN; "
            "envios desse canal falharão em runtime"
        )
    if "email" in configured and (
        not app_settings.smtp_host or not app_settings.smtp_from
    ):
        logger.warning(
            "canal email configurado sem SMTP_HOST/SMTP_FROM; "
            "envios desse canal falharão em runtime"
        )


def create_app() -> FastAPI:
    configure_logging("notifications-api", fallback_to_text=True)
    silence_http_client_loggers()
    _warn_unready_channels(settings)

    application = FastAPI(
        title="LINX Notifications API",
        docs_url="/docs" if settings.environment != "production" else None,
        redoc_url="/redoc" if settings.environment != "production" else None,
        openapi_url=(
            "/openapi.json" if settings.environment != "production" else None
        ),
    )
    install_request_id_middleware(application)

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post(
        "/api/v1/notifications/application",
        response_model=NotificationResponse,
    )
    def notify_application_endpoint(
        payload: NotificationRequest,
        _token: None = Depends(require_service_token),
    ) -> NotificationResponse:
        result = notify_application(
            str(payload.application_id),
            payload.message,
            action_type=payload.action_type,
            subject=payload.subject,
            alert_id=(
                str(payload.alert_id) if payload.alert_id is not None else None
            ),
            email_to=payload.email_to or None,
            telegram_chat_ids=payload.telegram_chat_ids or None,
        )
        return NotificationResponse.model_validate(result)

    return application


app = create_app()
