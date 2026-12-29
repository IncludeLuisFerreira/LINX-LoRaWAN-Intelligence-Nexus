"""Rotas externas de downlinks (#375)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.models.tenant_quota import QUOTA_DOWNLINKS_PER_DAY
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from sqlalchemy.orm import Session

from control_api.auth import require_external_scope
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client
from control_api.routes.external.apps import ensure_app
from control_api.routes.external.audit import audit_external_request
from control_api.schemas import DownlinkResponse, _decode_downlink_payload
from control_api.services.audit_service import actor_from_credential
from control_api.services.downlink_service import DownlinkService
from control_api.services.plan_limits import (
    PLAN_LIMIT_RESPONSES,
    apply_usage_warning_header,
    plan_usage_warning,
)

router = APIRouter(tags=["External"])


class ExternalDownlinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data: str = Field(min_length=1)
    f_port: int = Field(default=1, ge=1, le=223)
    confirmed: bool = False

    _payload_bytes: bytes = PrivateAttr()

    @model_validator(mode="after")
    def _cache_decoded_payload(self) -> "ExternalDownlinkCreate":
        self._payload_bytes = _decode_downlink_payload(self.data)
        return self

    def decoded_payload(self) -> bytes:
        return self._payload_bytes


@router.post(
    "/apps/{app_id}/devices/{dev_eui}/downlinks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DownlinkResponse,
    responses=PLAN_LIMIT_RESPONSES,
)
def enqueue_app_downlink(
    app_id: UUID4,
    dev_eui: str,
    payload: ExternalDownlinkCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    credential: ApiCredential = Depends(
        require_external_scope("downlinks:write")
    ),
    _audit: None = Depends(audit_external_request),
    response: Response = None,  # type: ignore[assignment]
) -> DownlinkResponse:
    ensure_app(credential, app_id)
    result = DownlinkService().enqueue(
        db,
        chirpstack,
        app_id,
        dev_eui,
        payload.decoded_payload(),
        payload.f_port,
        payload.confirmed,
        audit_actor=actor_from_credential(credential),
    )
    application = db.get(Application, app_id)
    if application is not None:
        apply_usage_warning_header(
            response,
            plan_usage_warning(
                db,
                application.tenant_id,
                QUOTA_DOWNLINKS_PER_DAY,
                app_id=app_id,
            ),
        )
    return result
