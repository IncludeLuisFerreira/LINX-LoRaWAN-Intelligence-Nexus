"""Rotas internas da API externa consumidas pelo integration-edge (#367).

Todas as rotas vivem sob ``/internal/v1`` e exigem ``X-Edge-Service-Token``.
A identidade é revalidada no banco (``get_revalidated_credential``) e o
``app_id`` do path **sempre** precisa coincidir com o da credencial; qualquer
divergência responde ``404`` sem vazar dados de outra aplicação.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from chirpstack_api import api
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Response,
    status,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4
from linx_shared.crypto import encrypt_app_key
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_DEVICES,
    QUOTA_DOWNLINKS_PER_DAY,
)
from linx_shared.models.usage import USAGE_DEVICES
from linx_shared.retention_plan import resolve_tags_plan
from linx_shared.schemas.application import ApplicationResponse
from linx_shared.schemas.device import (
    DeviceCreate,
    DeviceResponse,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from control_api.chirpstack import ChirpStackClient
from control_api.config import _tenant_edge_base_url, settings
from control_api.dependencies import get_chirpstack_client
from control_api.models import Alert, Rule
from control_api.require_scope import (
    APP_ID_HEADER,
    require_edge_token,
    require_scope,
)
from control_api.schemas import DownlinkResponse, _decode_downlink_payload
from control_api.services import metering
from control_api.services.audit_service import (
    actor_from_edge,
    record_audit,
)
from control_api.services.device_service import (
    DEVICE_APP_DEV_EUI_CONSTRAINT,
    expand_telemetry_fields,
    integrity_constraint_name,
)
from control_api.services.downlink_service import DownlinkService
from control_api.services.plan_limits import (
    PLAN_LIMIT_RESPONSES,
    apply_usage_warning_header,
    check_plan_limit,
    plan_usage_warning,
)
from control_api.telemetry_read_credentials import decrypt_credentials

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/internal/v1",
    tags=["Internal"],
    dependencies=[Depends(require_edge_token)],
)


class ExternalDeviceCreate(DeviceCreate):
    """Payload externo: ``app_id`` vem sempre do path/credencial."""

    app_id: UUID4 | None = None  # type: ignore[assignment]


class ExternalDownlinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payload: str = Field(min_length=1)
    f_port: int = Field(default=1, ge=1, le=223)
    confirmed: bool = False

    _payload_bytes: bytes = PrivateAttr()

    @model_validator(mode="after")
    def _cache_decoded_payload(self) -> "ExternalDownlinkCreate":
        self._payload_bytes = _decode_downlink_payload(self.payload)
        return self

    def decoded_payload(self) -> bytes:
        return self._payload_bytes


class ExternalAlertResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    rule_id: UUID4
    dev_eui: str
    triggered_at: datetime
    message: str
    notified: bool


class TelemetryEdgeUrlResponse(BaseModel):
    telemetry_edge_url: str


class TelemetryReadCredentialResponse(BaseModel):
    enabled: bool
    token_hash: str | None
    token_prefix: str | None


class RetentionPolicyResponse(BaseModel):
    # Slug da whitelist; None quando ausente/desconhecido (edge usa fallback).
    plan: str | None


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Application not found!",
    )


def _ensure_app(credential: ApiCredential, app_id: uuid.UUID) -> None:
    """O app do path tem que ser o app da credencial revalidada."""
    if credential.application_id != app_id:
        raise _not_found()


def _load_app(db: Session, app_id: uuid.UUID) -> Application:
    application = db.get(Application, app_id)
    if application is None:
        raise _not_found()
    return application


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
    "/applications/{app_id}/telemetry-edge-url",
    status_code=status.HTTP_200_OK,
    response_model=TelemetryEdgeUrlResponse,
)
def get_telemetry_edge_url(
    app_id: UUID4,
    db: Session = Depends(get_db),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
) -> TelemetryEdgeUrlResponse:
    """Resolve o edge do tenant para o integration-edge (auth de serviço)."""
    if x_linx_app_id is not None:
        try:
            header_app_id = uuid.UUID(x_linx_app_id)
        except (TypeError, ValueError):
            raise _not_found()
        if header_app_id != app_id:
            raise _not_found()
    if db.get(Application, app_id) is None:
        raise _not_found()
    return TelemetryEdgeUrlResponse(
        telemetry_edge_url=_tenant_edge_base_url(db, app_id)
    )


@router.get(
    "/applications/{app_id}/telemetry-read-credential",
    status_code=status.HTTP_200_OK,
    response_model=TelemetryReadCredentialResponse,
)
def get_telemetry_read_credential(
    app_id: UUID4,
    db: Session = Depends(get_db),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
) -> TelemetryReadCredentialResponse:
    """Sincroniza o hash/estado da credencial de leitura do tenant."""
    if x_linx_app_id is None:
        raise _not_found()
    try:
        header_app_id = uuid.UUID(x_linx_app_id)
    except (TypeError, ValueError):
        raise _not_found()
    if header_app_id != app_id:
        raise _not_found()
    if db.get(Application, app_id) is None:
        raise _not_found()

    integration = db.scalar(
        select(BoardIntegration)
        .where(
            BoardIntegration.application_id == app_id,
            BoardIntegration.kind == "thingsboard",
        )
        .order_by(BoardIntegration.created_at, BoardIntegration.id)
        .limit(1)
    )
    if integration is None:
        return TelemetryReadCredentialResponse(
            enabled=False, token_hash=None, token_prefix=None
        )

    credentials = decrypt_credentials(integration.credentials_encrypted)
    return TelemetryReadCredentialResponse(
        enabled=integration.enabled,
        token_hash=credentials.get("token_hash"),
        token_prefix=credentials.get("token_prefix"),
    )


@router.get(
    "/applications/{app_id}/retention-policy",
    status_code=status.HTTP_200_OK,
    response_model=RetentionPolicyResponse,
)
def get_retention_policy(
    app_id: UUID4,
    db: Session = Depends(get_db),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
) -> RetentionPolicyResponse:
    """Devolve só o plano whitelisted da app/tenant do chamador (#449)."""
    if x_linx_app_id is None:
        raise _not_found()
    try:
        header_app_id = uuid.UUID(x_linx_app_id)
    except (TypeError, ValueError):
        raise _not_found()
    if header_app_id != app_id:
        raise _not_found()
    application = db.get(Application, app_id)
    if application is None:
        raise _not_found()
    tenant = db.get(Tenant, application.tenant_id)
    return RetentionPolicyResponse(
        plan=resolve_tags_plan(tenant.tags if tenant is not None else None)
    )


@router.get(
    "/apps/{app_id}",
    status_code=status.HTTP_200_OK,
    response_model=ApplicationResponse,
)
def get_app(
    app_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("apps:read")),
):
    _ensure_app(credential, app_id)
    return _load_app(db, app_id)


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
    credential: ApiCredential = Depends(require_scope("devices:read")),
):
    _ensure_app(credential, app_id)
    return db.scalars(
        select(Device)
        .options(selectinload(Device.telemetry_fields))
        .filter(Device.app_id == app_id)
        .order_by(Device.created_at, Device.id)
        .offset(skip)
        .limit(limit)
    ).all()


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
    credential: ApiCredential = Depends(require_scope("devices:write")),
):
    _ensure_app(credential, app_id)
    application = _load_app(db, app_id)

    # O app_id do corpo, se enviado, é ignorado: o path/credencial manda.
    device_payload = DeviceCreate(
        **{**payload.model_dump(exclude={"app_id"}), "app_id": app_id}
    )
    check_plan_limit(
        db,
        application.tenant_id,
        QUOTA_DEVICES,
        delta=1,
        app_id=app_id,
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

    if str(device_payload.device_profile_id) not in {
        profile.id for profile in profiles
    }:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Device profile not found for this tenant!",
        )

    normalized = device_payload.dev_eui.strip().lower()
    existing = db.scalar(
        select(Device).where(
            Device.app_id == app_id,
            Device.dev_eui == normalized,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Device already exists!",
        )

    # Expande o preset ANTES de tocar o ChirpStack (#409): sensor_type inválido
    # falha com 400 sem efeito colateral.
    fields = expand_telemetry_fields(device_payload.sensor_type)

    encrypted_app_key = encrypt_app_key(
        device_payload.app_key, settings.app_key_encryption_key_bytes
    )

    chirpstack_device = api.Device(
        dev_eui=normalized,
        name=f"device-{normalized}",
        application_id=str(app_id),
        device_profile_id=str(device_payload.device_profile_id),
        join_eui=device_payload.join_eui,
    )
    created = False
    try:
        chirpstack.create_device(chirpstack_device)
        created = True
        chirpstack.create_device_keys(normalized, device_payload.app_key)
    except ExternalServiceError as exc:
        if created:
            _delete_device_best_effort(chirpstack, normalized)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to provision device in ChirpStack: {exc.message}",
        ) from exc

    new_device = Device(
        dev_eui=normalized,
        app_id=app_id,
        join_eui=device_payload.join_eui,
        app_key=encrypted_app_key,
        device_profile_id=device_payload.device_profile_id,
        nickname=device_payload.nickname,
        sensor_type=device_payload.sensor_type,
        telemetry_fields=fields,
    )
    db.add(new_device)
    try:
        db.commit()
    except IntegrityError as exc:
        constraint = integrity_constraint_name(exc)
        db.rollback()
        winner = db.scalar(
            select(Device.id).where(
                Device.app_id == app_id,
                Device.dev_eui == normalized,
            )
        )
        if winner is not None:
            logger.warning(
                "internal device commit conflict; winner exists app_id=%s "
                "dev_eui=%s constraint=%s; skipping provider deprovision",
                app_id,
                normalized,
                constraint,
            )
        elif created and constraint == DEVICE_APP_DEV_EUI_CONSTRAINT:
            _delete_device_best_effort(chirpstack, normalized)
        else:
            logger.warning(
                "internal device commit conflict constraint=%s app_id=%s "
                "dev_eui=%s created=%s; skipping deprovision",
                constraint,
                app_id,
                normalized,
                created,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Device already exists!",
        ) from None
    db.refresh(new_device)
    metering.record_usage(
        tenant_id=application.tenant_id,
        app_id=new_device.app_id,
        metric=USAGE_DEVICES,
        delta=1,
        event_id=f"device:{new_device.id}",
    )
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_edge(
            credential, app_id=app_id, dev_eui=new_device.dev_eui
        ),
        action="create",
        resource_type="device",
        resource_id=new_device.id,
        delta={
            "dev_eui": new_device.dev_eui,
            "app_id": str(app_id),
            "nickname": new_device.nickname,
            "sensor_type": new_device.sensor_type,
        },
    )
    apply_usage_warning_header(
        response,
        plan_usage_warning(
            db, application.tenant_id, QUOTA_DEVICES, app_id=app_id
        ),
    )
    return new_device


@router.delete(
    "/apps/{app_id}/devices/{dev_eui}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_app_device(
    app_id: UUID4,
    dev_eui: str,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    credential: ApiCredential = Depends(require_scope("devices:write")),
):
    _ensure_app(credential, app_id)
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

    application = _load_app(db, app_id)
    db.delete(device)
    db.commit()
    _delete_device_best_effort(chirpstack, normalized)
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_edge(credential, app_id=app_id, dev_eui=normalized),
        action="delete",
        resource_type="device",
        resource_id=device.id,
        delta={"dev_eui": normalized, "app_id": str(app_id)},
    )
    return None


@router.get(
    "/apps/{app_id}/alerts",
    status_code=status.HTTP_200_OK,
    response_model=list[ExternalAlertResponse],
)
def list_app_alerts(
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("alerts:read")),
):
    _ensure_app(credential, app_id)
    # Alert não guarda application_id: o vínculo vem pela Rule.
    return db.scalars(
        select(Alert)
        .join(Rule, Alert.rule_id == Rule.id)
        .where(Rule.application_id == app_id)
        .order_by(Alert.triggered_at.desc(), Alert.id)
        .offset(skip)
        .limit(limit)
    ).all()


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
    credential: ApiCredential = Depends(require_scope("downlinks:write")),
    response: Response = None,  # type: ignore[assignment]
) -> DownlinkResponse:
    _ensure_app(credential, app_id)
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

    result = DownlinkService().enqueue(
        db,
        chirpstack,
        app_id,
        device.dev_eui,
        payload.decoded_payload(),
        payload.f_port,
        payload.confirmed,
        audit_actor=actor_from_edge(
            credential, app_id=app_id, dev_eui=device.dev_eui
        ),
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
