"""Regra de negócio de devices compartilhada pelas rotas (#375)."""

from __future__ import annotations

import logging
import uuid

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.crypto import encrypt_app_key
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.schemas.device import DeviceCreate
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.chirpstack import ChirpStackClient
from control_api.config import settings

logger = logging.getLogger(__name__)


class DeviceService:
    """Operações de device sem dependência de FastAPI de autenticação."""

    def list_for_app(
        self, db: Session, app_id: uuid.UUID, skip: int, limit: int
    ) -> list[Device]:
        return list(
            db.scalars(
                select(Device)
                .filter(Device.app_id == app_id)
                .order_by(Device.created_at, Device.id)
                .offset(skip)
                .limit(limit)
            ).all()
        )

    def provision(
        self,
        db: Session,
        chirpstack: ChirpStackClient,
        payload: DeviceCreate,
    ) -> Device:
        application = db.get(Application, payload.app_id)
        if application is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Application not found!",
            )

        try:
            profiles = chirpstack.list_device_profiles(
                str(application.tenant_id)
            )
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to validate device profile in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc

        if str(payload.device_profile_id) not in {
            profile.id for profile in profiles
        }:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Device profile not found for this tenant!",
            )

        existing = (
            db.query(Device).filter(Device.dev_eui == payload.dev_eui).first()
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Device already exists!",
            )

        encrypted_app_key = encrypt_app_key(
            payload.app_key, settings.app_key_encryption_key_bytes
        )

        created = False
        try:
            chirpstack.create_device_for_app(
                dev_eui=payload.dev_eui,
                application_id=str(payload.app_id),
                device_profile_id=str(payload.device_profile_id),
                join_eui=payload.join_eui,
            )
            created = True
            chirpstack.create_device_keys(payload.dev_eui, payload.app_key)
        except ExternalServiceError as exc:
            if created:
                self._delete_device_best_effort(chirpstack, payload.dev_eui)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to provision device in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc

        new_device = Device(
            dev_eui=payload.dev_eui,
            app_id=payload.app_id,
            join_eui=payload.join_eui,
            app_key=encrypted_app_key,
            device_profile_id=payload.device_profile_id,
            nickname=payload.nickname,
        )
        db.add(new_device)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            # Não compensar o ChirpStack aqui: numa corrida de dev_eui, o
            # registro vencedor pode pertencer a outra request; deletar
            # removeria o device correto. A UNIQUE do banco resolve.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Device already exists!",
            ) from None
        db.refresh(new_device)
        return new_device

    def remove_by_dev_eui(
        self,
        db: Session,
        chirpstack: ChirpStackClient,
        app_id: uuid.UUID,
        dev_eui: str,
    ) -> None:
        normalized = dev_eui.lower()
        device = db.scalar(
            select(Device).where(
                Device.dev_eui == normalized, Device.app_id == app_id
            )
        )
        if device is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Device not found!",
            )

        db.delete(device)
        db.commit()
        self._delete_device_best_effort(chirpstack, normalized)

    def update_nickname(
        self, db: Session, device_id: uuid.UUID, nickname: str | None
    ) -> Device:
        device = db.get(Device, device_id)
        if not device:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Device not found!",
            )
        device.nickname = nickname
        db.commit()
        db.refresh(device)
        return device

    @staticmethod
    def _delete_device_best_effort(
        chirpstack: ChirpStackClient, dev_eui: str
    ) -> None:
        try:
            chirpstack.delete_device(dev_eui)
        except ExternalServiceError:
            logger.warning(
                "Failed to delete device %s in ChirpStack; continuing",
                dev_eui,
            )
