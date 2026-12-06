from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.schemas.device_profile import DeviceProfileResponse
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client

router = APIRouter(prefix="/api/v1/device-profile", tags=["device profile"])


@router.get(
    "/",
    status_code=status.HTTP_200_OK,
    response_model=list[DeviceProfileResponse],
)
def list_device_profiles(
    app_id: UUID4,
    db: Session = Depends(get_db),
    chirpstack_client: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(get_current_principal),
):
    application = db.get(Application, app_id)
    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(principal, application.tenant_id)

    try:
        return [
            DeviceProfileResponse(id=p.id, name=p.name)
            for p in chirpstack_client.list_device_profiles(
                str(application.tenant_id)
            )
        ]
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to list device profiles: {exc.message}",
        ) from exc
