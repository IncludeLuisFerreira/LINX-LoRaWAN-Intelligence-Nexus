from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.authorization import ensure_tenant_access, require_permission
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.schemas import DownlinkCreate, DownlinkResponse

router = APIRouter(prefix="/api/v1", tags=["Downlink"])


@router.post(
    "/downlinks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DownlinkResponse,
)
def create_downlink(
    payload: DownlinkCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(require_permission("downlink:create")),
) -> DownlinkResponse:
    device = db.scalar(
        select(Device).where(Device.dev_eui == payload.dev_eui)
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

    try:
        chirpstack.enqueue(
            dev_eui=device.dev_eui,
            data=payload.decoded_payload(),
            f_port=payload.f_port,
            confirmed=payload.confirmed,
        )
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to enqueue downlink in ChirpStack: {exc.message}",
        ) from exc

    return DownlinkResponse(status="queued")
