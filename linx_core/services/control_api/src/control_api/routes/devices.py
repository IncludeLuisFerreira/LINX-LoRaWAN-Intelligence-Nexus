from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.schemas.device import (
    DeviceCreate,
    DeviceResponse,
    DeviceUpdate,
)
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.services.device_service import DeviceService

router = APIRouter(prefix="/api/v1", tags=["Device"])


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

    return DeviceService().list_for_app(db, app_id, skip, limit)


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

    return DeviceService().provision(db, chirpstack, payload)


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
    nickname = data.get("nickname", device.nickname)
    return DeviceService().update_nickname(db, device_id, nickname)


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

    DeviceService().remove_by_dev_eui(
        db, chirpstack, application.id, device.dev_eui
    )
    return None
