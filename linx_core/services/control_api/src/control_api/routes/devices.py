import logging

from chirpstack_api import api
from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4
from linx_shared.crypto import encrypt_app_key
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.schemas.device import (
    DeviceCreate,
    DeviceResponse,
    DeviceUpdate,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.dependencies import get_chirpstack_client

router = APIRouter(prefix="/api/v1", tags=["Device"])

logger = logging.getLogger(__name__)


def _delete_device_best_effort(
    chirpstack: ChirpStackClient, dev_eui: str
) -> None:
    try:
        chirpstack.delete_device(dev_eui)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete device %s in ChirpStack; continuing", dev_eui
        )


@router.get(
    "/devices",
    status_code=status.HTTP_200_OK,
    response_model=list[DeviceResponse],
)
def list_devices(
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    application = db.get(Application, app_id)
    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(principal, application.tenant_id)

    devices = db.scalars(
        select(Device)
        .filter(Device.app_id == app_id)
        .order_by(Device.created_at, Device.id)
        .offset(skip)
        .limit(limit)
    ).all()
    return devices


@router.post(
    "/devices",
    status_code=status.HTTP_201_CREATED,
    response_model=DeviceResponse,
)
def create_device(
    payload: DeviceCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(get_current_principal),
):
    application = db.get(Application, payload.app_id)
    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(
        principal,
        application.tenant_id,
        write=True,
        device_write=True,
    )

    try:
        profiles = chirpstack.list_device_profiles(str(application.tenant_id))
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

    chirpstack_device = api.Device(
        dev_eui=payload.dev_eui,
        name=f"device-{payload.dev_eui}",
        application_id=str(payload.app_id),
        device_profile_id=str(payload.device_profile_id),
        join_eui=payload.join_eui,
    )
    created = False
    try:
        chirpstack.create_device(chirpstack_device)
        created = True
        chirpstack.create_device_keys(payload.dev_eui, payload.app_key)
    except ExternalServiceError as exc:
        if created:
            _delete_device_best_effort(chirpstack, payload.dev_eui)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to provision device in ChirpStack: {exc.message}",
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
        # Não compensar o ChirpStack aqui: numa corrida de dev_eui, o registro
        # vencedor pode pertencer a outra request; deletar removeria o device
        # correto. A UNIQUE do banco resolve o conflito local.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Device already exists!",
        ) from None
    db.refresh(new_device)
    return new_device


@router.patch(
    "/devices/{device_id}",
    status_code=status.HTTP_200_OK,
    response_model=DeviceResponse,
)
def update_device(
    device_id: UUID4,
    payload: DeviceUpdate,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found!",
        )
    application = db.get(Application, device.app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(
        principal,
        application.tenant_id,
        write=True,
        device_write=True,
    )
    data = payload.model_dump(exclude_unset=True)
    if "nickname" in data:
        device.nickname = data["nickname"]
    db.commit()
    db.refresh(device)
    return device


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_device(
    device_id: UUID4,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(get_current_principal),
):
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found!",
        )
    application = db.get(Application, device.app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(
        principal,
        application.tenant_id,
        write=True,
        device_write=True,
    )

    dev_eui = device.dev_eui
    db.delete(device)
    db.commit()
    _delete_device_best_effort(chirpstack, dev_eui)
    return None
