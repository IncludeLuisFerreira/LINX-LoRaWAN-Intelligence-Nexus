"""Rotas externas de devices (#375)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.device import Device
from linx_shared.models.tenant_quota import QUOTA_DEVICES
from linx_shared.schemas.device import DeviceCreate, DeviceResponse
from sqlalchemy.orm import Session

from control_api.auth import require_external_scope
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.routes.external.apps import ensure_app, load_app
from control_api.routes.external.audit import audit_external_request
from control_api.services.audit_service import (
    actor_from_credential,
    record_audit,
)
from control_api.services.device_service import DeviceService
from control_api.services.plan_limits import (
    PLAN_LIMIT_RESPONSES,
    apply_usage_warning_header,
    plan_usage_warning,
)

router = APIRouter(tags=["External"])


class ExternalDeviceCreate(DeviceCreate):
    """Payload externo: ``app_id`` vem sempre do path/credencial."""

    app_id: UUID4 | None = None  # type: ignore[assignment]


@router.get(
    "/apps/{app_id}/devices",
    status_code=status.HTTP_200_OK,
    response_model=list[DeviceResponse],
)
def list_app_devices(
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(
        require_external_scope("devices:read")
    ),
    _audit: None = Depends(audit_external_request),
) -> list[Device]:
    ensure_app(credential, app_id)
    return DeviceService().list_for_app(db, app_id, skip, limit)


@router.post(
    "/apps/{app_id}/devices",
    status_code=status.HTTP_201_CREATED,
    response_model=DeviceResponse,
    responses=PLAN_LIMIT_RESPONSES,
)
def create_app_device(
    app_id: UUID4,
    payload: ExternalDeviceCreate,
    response: Response = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    credential: ApiCredential = Depends(
        require_external_scope("devices:write")
    ),
    _audit: None = Depends(audit_external_request),
) -> Device:
    ensure_app(credential, app_id)
    application = load_app(db, app_id)

    # O app_id do corpo, se enviado, é ignorado: o path/credencial manda.
    device_payload = DeviceCreate(
        **{**payload.model_dump(exclude={"app_id"}), "app_id": app_id}
    )
    device = DeviceService().provision(db, chirpstack, device_payload)
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_credential(credential),
        action="create",
        resource_type="device",
        resource_id=device.id,
        delta={
            "dev_eui": device.dev_eui,
            "app_id": str(app_id),
            "nickname": device.nickname,
            "sensor_type": device.sensor_type,
        },
    )
    apply_usage_warning_header(
        response,
        plan_usage_warning(
            db, application.tenant_id, QUOTA_DEVICES, app_id=app_id
        ),
    )
    return device


@router.delete(
    "/apps/{app_id}/devices/{dev_eui}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_app_device(
    app_id: UUID4,
    dev_eui: str,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    credential: ApiCredential = Depends(
        require_external_scope("devices:write")
    ),
    _audit: None = Depends(audit_external_request),
) -> None:
    ensure_app(credential, app_id)
    application = load_app(db, app_id)
    normalized = dev_eui.lower()
    DeviceService().remove_by_dev_eui(db, chirpstack, app_id, dev_eui)
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_credential(credential),
        action="delete",
        resource_type="device",
        resource_id=normalized,
        delta={"dev_eui": normalized, "app_id": str(app_id)},
    )
    return None
