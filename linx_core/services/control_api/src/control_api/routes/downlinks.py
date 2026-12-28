from fastapi import APIRouter, Depends, status
from linx_shared.db.base import get_db
from sqlalchemy.orm import Session

from control_api.authorization import require_permission
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.rate_limit import tenant_rate_limit
from control_api.schemas import DownlinkCreate, DownlinkResponse
from control_api.services.audit_service import actor_from_principal
from control_api.services.device_lookup import resolve_device_for_principal
from control_api.services.downlink_service import DownlinkService
from control_api.services.quota import TENANT_QUOTA_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["Downlink"])


@router.post(
    "/downlinks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DownlinkResponse,
    responses=TENANT_QUOTA_RESPONSES,
    deprecated=True,
)
def create_downlink(
    payload: DownlinkCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(require_permission("downlink:create")),
) -> DownlinkResponse:
    """Rota legada sem app/tenant no path (depreciada; usar rota externa).

    Filtra devices pelos apps/tenants do principal e responde 409 quando o
    mesmo DevEUI existe em mais de uma aplicação acessível.
    """
    device, application = resolve_device_for_principal(
        db, payload.dev_eui, principal
    )
    tenant_rate_limit(str(application.tenant_id))

    return DownlinkService().enqueue(
        db,
        chirpstack,
        application.id,
        device.dev_eui,
        payload.decoded_payload(),
        payload.f_port,
        payload.confirmed,
        audit_actor=actor_from_principal(principal),
    )
