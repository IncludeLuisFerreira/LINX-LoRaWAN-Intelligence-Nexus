"""Regra de negócio de downlinks compartilhada pelas rotas (#375/#376)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.providers.base import (
    ProviderError,
    ProviderUnsupportedOperation,
)
from control_api.providers.factory import get_adapter
from control_api.schemas import DownlinkResponse
from control_api.services.network_connection_service import (
    resolve_device_connection,
)


class DownlinkService:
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
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to enqueue downlink in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc
        except ProviderError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=("Failed to enqueue downlink in ChirpStack: " f"{exc}"),
            ) from exc

        return DownlinkResponse(status="queued")
