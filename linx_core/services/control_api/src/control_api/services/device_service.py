"""Regra de negócio de devices compartilhada pelas rotas (#375/#376)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.crypto import encrypt_app_key
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.telemetry_field import TelemetryField
from linx_shared.models.tenant_quota import QUOTA_DEVICES
from linx_shared.schemas.device import DeviceCreate
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from control_api.config import settings
from control_api.providers.base import (
    DeviceProfileNotFound,
    ProviderError,
    ProviderPermanentError,
    ProviderValidationError,
)
from control_api.providers.factory import get_adapter
from control_api.sensor_types import resolve_sensor_type
from control_api.services.network_connection_service import (
    resolve_default_connection,
    resolve_device_connection,
)
from control_api.services.quota import enforce_tenant_quota

logger = logging.getLogger(__name__)


def expand_telemetry_fields(sensor_type: str | None) -> list[TelemetryField]:
    """Expande o preset ``sensor_type`` em linhas ``TelemetryField``.

    Levanta 400 para um ``sensor_type`` desconhecido, para que o chamador
    falhe antes de provisionar no provedor. ``None``/vazio → sem linhas.
    """
    if not sensor_type:
        return []
    template = resolve_sensor_type(sensor_type)
    if template is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown sensor_type",
        )
    return [
        TelemetryField(
            field_name=field.field_name,
            label=field.label,
            unit=field.unit,
            chart_type=field.chart_type,
            aggregation=field.aggregation,
            min_value=field.min,
            max_value=field.max,
            sort_order=field.sort_order,
        )
        for field in template.fields
    ]


class DeviceService:
    """Operações de device sem dependência de FastAPI de autenticação."""

    def list_for_app(
        self, db: Session, app_id: uuid.UUID, skip: int, limit: int
    ) -> list[Device]:
        return list(
            db.scalars(
                select(Device)
                .options(selectinload(Device.telemetry_fields))
                .filter(Device.app_id == app_id)
                .order_by(Device.created_at, Device.id)
                .offset(skip)
                .limit(limit)
            ).all()
        )

    def provision(
        self,
        db: Session,
        chirpstack: Any,
        payload: DeviceCreate,
    ) -> Device:
        application = db.get(Application, payload.app_id)
        if application is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Application not found!",
            )

        connection = resolve_default_connection(db, application)
        adapter = get_adapter(connection, chirpstack_client=chirpstack)

        existing = (
            db.query(Device).filter(Device.dev_eui == payload.dev_eui).first()
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Device already exists!",
            )

        # Expande o preset em linhas de telemetry_field ANTES de provisionar no
        # provedor: um sensor_type inválido falha rápido, sem efeito colateral
        # no ChirpStack nem linhas parciais (#409).
        fields = expand_telemetry_fields(payload.sensor_type)

        # Cota na mesma transação que insere o Device, sob lock do tenant e
        # antes de provisionar no provedor.
        enforce_tenant_quota(db, application.tenant_id, QUOTA_DEVICES)

        try:
            adapter.provision_device(payload, payload.app_key, connection)
        except DeviceProfileNotFound as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        except ProviderValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to validate device profile in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to provision device in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc
        except ProviderPermanentError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=("Failed to provision device in ChirpStack: " f"{exc}"),
            ) from exc
        except ProviderError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

        encrypted_app_key = encrypt_app_key(
            payload.app_key, settings.app_key_encryption_key_bytes
        )

        new_device = Device(
            dev_eui=payload.dev_eui,
            app_id=payload.app_id,
            join_eui=payload.join_eui,
            app_key=encrypted_app_key,
            device_profile_id=payload.device_profile_id,
            nickname=payload.nickname,
            sensor_type=payload.sensor_type,
            telemetry_fields=fields,
            network_connection_id=connection.id,
            external_provider_device_id=payload.dev_eui,
        )
        db.add(new_device)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            # Não compensar o provedor aqui: numa corrida de dev_eui, o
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
        chirpstack: Any,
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

        application = db.get(Application, app_id)
        if application is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Application not found!",
            )
        connection = resolve_device_connection(db, device, application)
        adapter = get_adapter(connection, chirpstack_client=chirpstack)

        db.delete(device)
        db.commit()
        self._delete_device_best_effort(adapter, connection, normalized)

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
        adapter: Any, connection: Any, dev_eui: str
    ) -> None:
        try:
            adapter.deprovision_device(dev_eui, connection)
        except (ExternalServiceError, ProviderError):
            logger.warning(
                "Failed to delete device %s in provider; continuing",
                dev_eui,
            )
