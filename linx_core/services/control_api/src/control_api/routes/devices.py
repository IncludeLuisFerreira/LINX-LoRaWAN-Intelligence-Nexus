import httpx2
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
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.dependencies import get_chirpstack_client
from control_api.rate_limit import tenant_rate_limit
from control_api.services.device_service import DeviceService
from control_api.services.quota import TENANT_QUOTA_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["Device"])

TELEMETRY_CONSUMER_PATH = "/telemetry"
TELEMETRY_SERVICE_TOKEN_HEADER = "X-Service-Token"


def _get_telemetry_client() -> httpx2.Client:
    return httpx2.Client(timeout=settings.telemetry_timeout_seconds)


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
    responses=TENANT_QUOTA_RESPONSES,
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
    tenant_rate_limit(str(application.tenant_id))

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


@router.get("/telemetry")
def get_telemetry_history(
    dev_eui: str,
    limit: int = Query(default=100, ge=1, le=1000),
    before: str | None = None,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    """Histórico REST de telemetria, autorizado por dono do device.

    O gateway expõe esta rota no lugar do ``telemetry_consumer`` porque a
    leitura REST interna exige ``X-Service-Token``. O `dev_eui` é único
    global, então ele basta para resolver a aplicação e aplicar o escopo de
    tenant. O token do consumer nunca sai do control_api.
    """
    device = db.scalar(
        select(Device).where(Device.dev_eui == dev_eui.strip().lower())
    )
    if device is None:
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
    ensure_tenant_access(principal, application.tenant_id)

    base_url = (settings.telemetry_consumer_url or "").strip().rstrip("/")
    service_token = (settings.telemetry_service_token or "").strip()
    if not base_url or not service_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry backend not configured",
        )

    params: dict[str, str | int] = {
        "dev_eui": device.dev_eui,
        "limit": limit,
    }
    if before is not None:
        params["before"] = before

    try:
        with _get_telemetry_client() as client:
            upstream = client.get(
                f"{base_url}{TELEMETRY_CONSUMER_PATH}",
                params=params,
                headers={TELEMETRY_SERVICE_TOKEN_HEADER: service_token},
            )
    except httpx2.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry backend unavailable",
        ) from exc

    if upstream.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid telemetry cursor",
        )
    if upstream.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry backend error",
        )
    try:
        return upstream.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry backend invalid response",
        ) from exc
