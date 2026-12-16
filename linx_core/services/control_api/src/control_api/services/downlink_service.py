"""Regra de negócio de downlinks compartilhada pelas rotas (#375/#376)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import DownlinkQueue
from control_api.providers.base import (
    ProviderError,
    ProviderUnsupportedOperation,
)
from control_api.providers.factory import get_adapter
from control_api.schemas import DownlinkResponse
from control_api.services.network_connection_service import (
    resolve_device_connection,
)

logger = logging.getLogger(__name__)


class DownlinkService:
    def __init__(
        self,
        *,
        max_attempts: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._max_attempts = (
            max_attempts
            if max_attempts is not None
            else settings.downlink_max_attempts
        )
        self._backoff_seconds = (
            backoff_seconds
            if backoff_seconds is not None
            else settings.downlink_backoff_seconds
        )
        self._backoff_max_seconds = (
            backoff_max_seconds
            if backoff_max_seconds is not None
            else settings.downlink_backoff_max_seconds
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _backoff(self, attempts: int) -> timedelta:
        seconds = min(
            self._backoff_seconds * (2 ** max(attempts - 1, 0)),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def enqueue(
        self,
        db: Session,
        chirpstack: Any,
        app_id: uuid.UUID,
        dev_eui: str,
        data: bytes,
        f_port: int,
        confirmed: bool,
    ) -> DownlinkResponse:
        normalized = dev_eui.lower()
        device = db.scalar(
            select(Device).where(
                Device.dev_eui == normalized,
                Device.app_id == app_id,
            )
        )
        if device is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Device not found!",
            )

        application = db.get(Application, app_id)
        if application is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Application not found!",
            )
        connection = resolve_device_connection(db, device, application)
        adapter = get_adapter(connection, chirpstack_client=chirpstack)

        try:
            adapter.send_downlink(
                device.dev_eui,
                data,
                f_port,
                confirmed,
                connection,
            )
        except ProviderUnsupportedOperation as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        except (ExternalServiceError, ProviderError) as exc:
            message = getattr(exc, "message", str(exc))
            attempts = 1
            row_status = (
                "failed" if attempts >= self._max_attempts else "pending"
            )
            row = DownlinkQueue(
                tenant_id=application.tenant_id,
                application_id=application.id,
                network_connection_id=getattr(connection, "id", None),
                dev_eui=device.dev_eui,
                payload=data,
                f_port=f_port,
                confirmed=confirmed,
                status=row_status,
                attempts=attempts,
                last_error=message[:2000],
                scheduled_at=self._now() + self._backoff(attempts),
            )
            db.add(row)
            db.commit()
            logger.warning(
                "downlink enqueue failed; queued dev_eui=%s status=%s "
                "attempts=%s error=%s",
                device.dev_eui,
                row_status,
                attempts,
                message,
            )
            return DownlinkResponse(status="queued")

        return DownlinkResponse(status="queued")
