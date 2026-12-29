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
from linx_shared.models.tenant_quota import QUOTA_DOWNLINKS_PER_DAY
from linx_shared.models.usage import (
    USAGE_BYTES_DOWNLINK,
    USAGE_DOWNLINKS,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import DownlinkQueue
from control_api.providers.base import (
    ProviderError,
    ProviderPermanentError,
    ProviderUnsupportedOperation,
    ProviderValidationError,
)
from control_api.providers.factory import get_adapter
from control_api.schemas import DownlinkResponse
from control_api.services import metering
from control_api.services.audit_service import (
    Actor,
    record_audit,
    system_actor,
)
from control_api.services.network_connection_service import (
    resolve_device_connection,
)
from control_api.services.plan_limits import check_plan_limit

logger = logging.getLogger(__name__)


class DownlinkService:
    def __init__(
        self,
        *,
        max_attempts: int | None = None,
        max_queue_size: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._max_attempts = (
            max_attempts
            if max_attempts is not None
            else settings.downlink_max_attempts
        )
        self._max_queue_size = (
            max_queue_size
            if max_queue_size is not None
            else settings.downlink_max_queue_size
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
        if self._backoff_seconds >= self._backoff_max_seconds:
            return timedelta(seconds=self._backoff_max_seconds)
        exponent = min(max(attempts - 1, 0), 30)
        seconds = min(
            self._backoff_seconds * (2**exponent),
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
        audit_actor: Actor | tuple[str, str] | None = None,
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
        check_plan_limit(
            db,
            application.tenant_id,
            QUOTA_DOWNLINKS_PER_DAY,
            delta=1,
            app_id=application.id,
        )

        try:
            adapter = get_adapter(connection, chirpstack_client=chirpstack)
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
        except (
            ProviderValidationError,
            ProviderPermanentError,
            ValueError,
        ) as exc:
            message = getattr(exc, "message", str(exc))
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to enqueue downlink in ChirpStack: {message}",
            ) from exc
        except (ExternalServiceError, ProviderError) as exc:
            message = getattr(exc, "message", str(exc))
            attempts = 1
            row_status = (
                "failed" if attempts >= self._max_attempts else "pending"
            )
            if row_status == "pending":
                db.scalar(
                    select(Application.id)
                    .where(Application.id == application.id)
                    .with_for_update()
                )
                pending_count = (
                    db.scalar(
                        select(func.count())
                        .select_from(DownlinkQueue)
                        .where(
                            DownlinkQueue.application_id == application.id,
                            DownlinkQueue.status == "pending",
                        )
                    )
                    or 0
                )
                if pending_count >= self._max_queue_size:
                    logger.warning(
                        "downlink queue full app_id=%s pending=%s limit=%s "
                        "dev_eui=%s",
                        application.id,
                        pending_count,
                        self._max_queue_size,
                        device.dev_eui,
                    )
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=("Downlink queue is full for this application"),
                    ) from exc
            row = DownlinkQueue(
                tenant_id=application.tenant_id,
                application_id=application.id,
                network_connection_id=getattr(connection, "id", None),
                provider_type=(
                    getattr(connection, "provider_type", None) or "chirpstack"
                ),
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
                "downlink enqueue failed; persisted dev_eui=%s status=%s "
                "attempts=%s error=%s",
                device.dev_eui,
                row_status,
                attempts,
                message,
            )
            if row_status == "failed":
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=(
                        "Failed to enqueue downlink in ChirpStack: "
                        f"{message}"
                    ),
                ) from exc
            record_audit(
                tenant_id=application.tenant_id,
                actor=audit_actor or system_actor("downlink"),
                action="create",
                resource_type="downlink",
                resource_id=device.dev_eui,
                delta={
                    "app_id": str(application.id),
                    "dev_eui": device.dev_eui,
                    "f_port": f_port,
                    "confirmed": confirmed,
                    "status": row_status,
                },
            )
            if row_status == "pending":
                event_key = f"downlink:queue:{row.id}"
                metering.record_usage(
                    tenant_id=application.tenant_id,
                    app_id=application.id,
                    metric=USAGE_DOWNLINKS,
                    delta=1,
                    event_id=event_key,
                )
                metering.record_usage(
                    tenant_id=application.tenant_id,
                    app_id=application.id,
                    metric=USAGE_BYTES_DOWNLINK,
                    delta=max(1, len(data)),
                    event_id=event_key,
                )
            return DownlinkResponse(status="queued")

        event_key = f"downlink:req:{uuid.uuid4()}"
        metering.record_usage(
            tenant_id=application.tenant_id,
            app_id=application.id,
            metric=USAGE_DOWNLINKS,
            delta=1,
            event_id=event_key,
        )
        metering.record_usage(
            tenant_id=application.tenant_id,
            app_id=application.id,
            metric=USAGE_BYTES_DOWNLINK,
            delta=max(1, len(data)),
            event_id=event_key,
        )
        record_audit(
            tenant_id=application.tenant_id,
            actor=audit_actor or system_actor("downlink"),
            action="create",
            resource_type="downlink",
            resource_id=device.dev_eui,
            delta={
                "app_id": str(application.id),
                "dev_eui": device.dev_eui,
                "f_port": f_port,
                "confirmed": confirmed,
                "status": "queued",
            },
        )
        return DownlinkResponse(status="queued")
