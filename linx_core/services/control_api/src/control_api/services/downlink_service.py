"""Regra de negócio de downlinks compartilhada pelas rotas (#375)."""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.chirpstack import ChirpStackClient
from control_api.schemas import DownlinkResponse


class DownlinkService:
    def enqueue(
        self,
        db: Session,
        chirpstack: ChirpStackClient,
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

        try:
            chirpstack.enqueue(
                dev_eui=device.dev_eui,
                data=data,
                f_port=f_port,
                confirmed=confirmed,
            )
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to enqueue downlink in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc

        return DownlinkResponse(status="queued")
