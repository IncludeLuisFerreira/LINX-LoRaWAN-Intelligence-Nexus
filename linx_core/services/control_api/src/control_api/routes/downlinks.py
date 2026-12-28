from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.authorization import ensure_tenant_access, require_permission
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.rate_limit import tenant_rate_limit
from control_api.schemas import DownlinkCreate, DownlinkResponse
from control_api.services.downlink_service import DownlinkService
from control_api.services.quota import TENANT_QUOTA_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["Downlink"])


@router.post(
    "/downlinks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DownlinkResponse,
    responses=TENANT_QUOTA_RESPONSES,
)
def create_downlink(
    payload: DownlinkCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(require_permission("downlink:create")),
) -> DownlinkResponse:
    device = db.scalar(select(Device).where(Device.dev_eui == payload.dev_eui))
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
    tenant_rate_limit(str(application.tenant_id))

    return DownlinkService().enqueue(
        db,
        chirpstack,
        application.id,
        payload.dev_eui,
        payload.decoded_payload(),
        payload.f_port,
        payload.confirmed,
    )
