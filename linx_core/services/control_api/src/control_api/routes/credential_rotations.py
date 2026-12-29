"""Endpoints admin auditados de rotação de credenciais derivadas (#451)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.clients.docker_provisioner import DockerProvisionerClient
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import require_admin
from control_api.dependencies import (
    get_docker_provisioner_client,
    get_mqtt_admin_client,
    get_rabbitmq_client,
)
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.services.audit_service import Actor, actor_from_principal
from control_api.services.credential_rotation import (
    CredentialRotationError,
    CredentialRotationService,
)

router = APIRouter(
    prefix="/api/v1/admin/credential-rotations",
    tags=["Admin Credential Rotation"],
)

ACTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_404_NOT_FOUND: {"description": "Application not found."},
    status.HTTP_409_CONFLICT: {
        "description": (
            "Invalid rotation state or concurrent start while active, grace "
            "or rolled_back without purge."
        )
    },
    status.HTTP_410_GONE: {
        "description": (
            "Rollback unavailable: rotation already purged or grace expired."
        )
    },
    status.HTTP_502_BAD_GATEWAY: {
        "description": (
            "Provisioner/broker failure or unconfirmed applied credential "
            "version (mixed deploy)."
        )
    },
}


class CredentialRotationActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_id: UUID4
    credential_type: str | None = None
    credential_types: list[str] | None = None


class CredentialRotationBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1)
    app_ids: list[UUID4] | None = None
    tenant_id: UUID4 | None = None
    credential_type: str | None = None
    credential_types: list[str] | None = None


class CredentialRotationStateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    app_id: UUID
    credential_type: str
    current_version: int
    previous_version: int | None
    status: str
    started_at: datetime
    grace_until: datetime | None
    purged_at: datetime | None
    created_by: str | None
    updated_at: datetime


class CredentialRotationStatusResponse(BaseModel):
    app_id: UUID
    states: list[CredentialRotationStateResponse]
    credential_types: list[str]


class CredentialRotationBatchItem(BaseModel):
    app_id: str
    credential_type: str
    action: str
    ok: bool
    status: str | None = None
    current_version: int | None = None
    status_code: int | None = None
    detail: str | None = None


class CredentialRotationBatchResponse(BaseModel):
    results: list[CredentialRotationBatchItem]


def _service(
    db: Session,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    provisioner: DockerProvisionerClient | None,
    principal: dict[str, Any] | None,
) -> CredentialRotationService:
    return CredentialRotationService(
        db=db,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )


def _actor(principal: dict[str, Any] | None) -> Actor:
    return actor_from_principal(principal)


def _raise(exc: CredentialRotationError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


def _run_action(
    action: str,
    payload: CredentialRotationActionRequest,
    *,
    db: Session,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    provisioner: DockerProvisionerClient | None,
    principal: dict[str, Any] | None,
) -> list[CredentialRotationStateResponse]:
    service = _service(db, rabbitmq, mqtt_admin, provisioner, principal)
    try:
        states = getattr(service, action)(
            payload.app_id,
            credential_type=payload.credential_type,
            credential_types=payload.credential_types,
            actor=_actor(principal),
        )
        db.commit()
    except CredentialRotationError as exc:
        db.rollback()
        raise _raise(exc) from exc
    for state in states:
        db.refresh(state)
    return [
        CredentialRotationStateResponse.model_validate(state)
        for state in states
    ]


@router.post(
    "/start",
    status_code=status.HTTP_201_CREATED,
    response_model=list[CredentialRotationStateResponse],
    responses=ACTION_RESPONSES,
)
def start_rotation(
    payload: CredentialRotationActionRequest,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _run_action(
        "start",
        payload,
        db=db,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )


@router.post(
    "/promote",
    status_code=status.HTTP_200_OK,
    response_model=list[CredentialRotationStateResponse],
    responses=ACTION_RESPONSES,
)
def promote_rotation(
    payload: CredentialRotationActionRequest,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _run_action(
        "promote",
        payload,
        db=db,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )


@router.post(
    "/rollback",
    status_code=status.HTTP_200_OK,
    response_model=list[CredentialRotationStateResponse],
    responses=ACTION_RESPONSES,
)
def rollback_rotation(
    payload: CredentialRotationActionRequest,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _run_action(
        "rollback",
        payload,
        db=db,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )


@router.post(
    "/purge",
    status_code=status.HTTP_200_OK,
    response_model=list[CredentialRotationStateResponse],
    responses=ACTION_RESPONSES,
)
def purge_rotation(
    payload: CredentialRotationActionRequest,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _run_action(
        "purge",
        payload,
        db=db,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )


@router.post(
    "/batch",
    status_code=status.HTTP_200_OK,
    response_model=CredentialRotationBatchResponse,
    responses=ACTION_RESPONSES,
)
def batch_rotation(
    payload: CredentialRotationBatchRequest,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    app_ids: list[UUID] = list(payload.app_ids or [])
    if payload.tenant_id is not None:
        app_ids.extend(
            list(
                db.scalars(
                    select(Application.id).where(
                        Application.tenant_id == payload.tenant_id
                    )
                ).all()
            )
        )
    if not app_ids:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="app_ids or tenant_id is required",
        )
    service = _service(db, rabbitmq, mqtt_admin, provisioner, principal)
    try:
        results = service.batch(
            action=payload.action,
            app_ids=app_ids,
            credential_type=payload.credential_type,
            credential_types=payload.credential_types,
            actor=_actor(principal),
        )
    except CredentialRotationError as exc:
        db.rollback()
        raise _raise(exc) from exc
    return CredentialRotationBatchResponse(
        results=[
            CredentialRotationBatchItem.model_validate(item)
            for item in results
        ]
    )


@router.get(
    "/status",
    status_code=status.HTTP_200_OK,
    response_model=CredentialRotationStatusResponse,
)
def rotation_status_query(
    app_id: UUID4 = Query(...),
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _status(app_id, db, rabbitmq, mqtt_admin, provisioner, principal)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=CredentialRotationStatusResponse,
)
def rotation_status_root(
    app_id: UUID4 = Query(...),
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _status(app_id, db, rabbitmq, mqtt_admin, provisioner, principal)


@router.get(
    "/{app_id}",
    status_code=status.HTTP_200_OK,
    response_model=CredentialRotationStatusResponse,
)
def rotation_status(
    app_id: UUID4,
    db: Session = Depends(get_db),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(require_admin),
):
    return _status(app_id, db, rabbitmq, mqtt_admin, provisioner, principal)


def _status(
    app_id: UUID,
    db: Session,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    provisioner: DockerProvisionerClient | None,
    principal: dict[str, Any] | None,
) -> CredentialRotationStatusResponse:
    service = _service(db, rabbitmq, mqtt_admin, provisioner, principal)
    try:
        states = service.status(app_id)
        db.commit()
    except CredentialRotationError as exc:
        db.rollback()
        raise _raise(exc) from exc
    return CredentialRotationStatusResponse(
        app_id=app_id,
        states=[
            CredentialRotationStateResponse.model_validate(state)
            for state in states
        ],
        credential_types=list(
            __import__(
                "linx_shared.security.credential_rotation",
                fromlist=["CREDENTIAL_TYPES"],
            ).CREDENTIAL_TYPES
        ),
    )
