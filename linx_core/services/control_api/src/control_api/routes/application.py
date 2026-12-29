import logging

import grpc
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from linx_shared.clients.docker_provisioner import (
    DockerProvisionerClient,
    ProvisionerClientError,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import derive_mqtt_tenant_password
from linx_shared.core.rabbitmq import (
    derive_tenant_password,
    tenant_namespace_regex,
    tenant_user,
    tenant_user_version,
)
from linx_shared.core.uuid4 import UUID4, ensure_uuid_v4
from linx_shared.db.base import get_db
from linx_shared.jobs.constants import JobStatus
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_APPLICATIONS,
    QUOTA_CONTAINERS,
)
from linx_shared.schemas.application import (
    ApplicationCreate,
    ApplicationResponse,
    ApplicationUpdate,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.dependencies import (
    get_chirpstack_client,
    get_docker_provisioner_client,
    get_mqtt_admin_client,
    get_rabbitmq_client,
)
from control_api.jobs import (
    create_provisioning_job,
    get_active_provisioning_job,
)
from control_api.models import CredentialRotationState
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.rate_limit import tenant_rate_limit
from control_api.schemas import JobAcceptedResponse
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.quota import (
    TENANT_QUOTA_RESPONSES,
    enforce_tenant_quotas,
)

router = APIRouter(prefix="/api/v1/tenant", tags=["Application"])

logger = logging.getLogger(__name__)


def _delete_application_best_effort(
    chirpstack: ChirpStackClient, application_id: str
) -> None:
    try:
        chirpstack.delete_application(application_id)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete application %s in ChirpStack; continuing",
            application_id,
        )


def _provision_rabbit_tenant(rabbitmq: RabbitMQClient, app_id: str) -> None:
    user = tenant_user(app_id)
    password = derive_tenant_password(app_id, settings.rabbitmq_tenant_secret)
    rabbitmq.put_user(user, password)
    rabbitmq.set_permissions(user, tenant_namespace_regex(app_id))


def _provision_mqtt_tenant(
    mqtt_admin: MqttAdminClient | None, app_id: str
) -> None:
    if mqtt_admin is None:
        logger.warning(
            "Mosquitto admin não configurado; isolamento MQTT por tenant "
            "fica desabilitado para a aplicação %s",
            app_id,
        )
        return
    password = derive_mqtt_tenant_password(
        app_id, settings.mosquitto_tenant_secret
    )
    mqtt_admin.provision_tenant(app_id, password)


def _credential_versions(db: Session | None, app_id: str) -> set[int]:
    versions: set[int] = {1}
    if db is None:
        return versions
    try:
        from uuid import UUID

        app_uuid = UUID(str(app_id))
    except (ValueError, TypeError):
        return versions
    states = db.scalars(
        select(CredentialRotationState).where(
            CredentialRotationState.app_id == app_uuid
        )
    ).all()
    for state in states:
        if state.current_version:
            versions.add(int(state.current_version))
        if state.previous_version:
            versions.add(int(state.previous_version))
    return versions


def _delete_tenant_user_best_effort(
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    app_id: str,
    *,
    db: Session | None = None,
) -> None:
    versions = _credential_versions(db, app_id)
    for version in sorted(versions):
        try:
            rabbitmq.delete_user(tenant_user_version(app_id, version))
        except ExternalServiceError:
            logger.warning(
                "Failed to delete RabbitMQ user v%s for application %s; "
                "continuing",
                version,
                app_id,
            )

    if mqtt_admin is None:
        return
    try:
        if hasattr(mqtt_admin, "delete_tenant_all"):
            mqtt_admin.delete_tenant_all(app_id, sorted(versions))
        else:
            for version in sorted(versions):
                mqtt_admin.delete_tenant_version(app_id, version)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete Mosquitto user for application %s; continuing",
            app_id,
        )


@router.post(
    "/{tenant_id}/applications",
    status_code=status.HTTP_201_CREATED,
    response_model=ApplicationResponse,
    responses=TENANT_QUOTA_RESPONSES,
)
def create_application(
    tenant_id: UUID4,
    payload: ApplicationCreate,
    response: Response,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    principal: dict | None = Depends(get_current_principal),
):
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id, write=True)
    tenant_rate_limit(str(tenant_id))
    enforce_tenant_quotas(
        db,
        tenant_id,
        (QUOTA_APPLICATIONS, QUOTA_CONTAINERS),
    )

    try:
        chirpstack_application_id = chirpstack.create_application(
            str(tenant_id), payload.name, payload.description
        )
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Failed to create application in ChirpStack: " f"{exc.message}"
            ),
        ) from exc

    try:
        application_uuid = ensure_uuid_v4(chirpstack_application_id)
    except ValueError:
        _delete_application_best_effort(chirpstack, chirpstack_application_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "ChirpStack returned invalid application ID: "
                f"{chirpstack_application_id}"
            ),
        )

    try:
        _provision_rabbit_tenant(rabbitmq, chirpstack_application_id)
    except ExternalServiceError as exc:
        _delete_application_best_effort(chirpstack, chirpstack_application_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to provision RabbitMQ tenant: {exc.message}",
        ) from exc

    try:
        _provision_mqtt_tenant(mqtt_admin, chirpstack_application_id)
    except ExternalServiceError as exc:
        _delete_tenant_user_best_effort(
            rabbitmq, mqtt_admin, chirpstack_application_id
        )
        _delete_application_best_effort(chirpstack, chirpstack_application_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to provision MQTT tenant: {exc.message}",
        ) from exc

    new_application = Application(
        id=application_uuid,
        tenant_id=tenant_id,
        name=payload.name,
        description=payload.description,
    )
    db.add(new_application)
    db.add(
        ApplicationInstance(
            app_id=application_uuid,
            status="pending",
            telemetry_edge_url=settings.telemetry_edge_url_for_app(
                application_uuid
            )
            or None,
        )
    )
    try:
        create_provisioning_job(
            db,
            tenant_id,
            application_uuid,
            settings.job_max_attempts,
            commit=False,
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        _delete_tenant_user_best_effort(
            rabbitmq, mqtt_admin, chirpstack_application_id
        )
        _delete_application_best_effort(chirpstack, chirpstack_application_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist application!",
        ) from None
    db.refresh(new_application)
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="application",
        resource_id=new_application.id,
        delta={
            "name": new_application.name,
            "description": new_application.description,
        },
    )
    response.headers["Location"] = (
        f"/api/v1/tenant/{tenant_id}/applications/{new_application.id}"
    )
    return new_application


@router.get(
    "/{tenant_id}/applications",
    status_code=status.HTTP_200_OK,
    response_model=list[ApplicationResponse],
)
def list_applications(
    tenant_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id)

    applications = db.scalars(
        select(Application)
        .filter(Application.tenant_id == tenant_id)
        .order_by(Application.created_at, Application.id)
        .offset(skip)
        .limit(limit)
    ).all()
    return applications


@router.get(
    "/{tenant_id}/applications/{application_id}",
    status_code=status.HTTP_200_OK,
    response_model=ApplicationResponse,
)
def get_application(
    tenant_id: UUID4,
    application_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id)

    application = db.get(Application, application_id)
    if not application or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return application


@router.post(
    "/{tenant_id}/applications/{application_id}/provision",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobAcceptedResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "Tenant or application not found."
        },
        **TENANT_QUOTA_RESPONSES,
    },
)
def provision_application(
    tenant_id: UUID4,
    application_id: UUID4,
    response: Response,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    """Enfileira o provisionamento assíncrono do container da aplicação.

    O control_api valida o vínculo tenant/application no banco e grava o
    job e a mensagem de outbox na mesma transação. A execução fica a cargo
    do worker de provisionamento, consumindo a fila pelo broker.
    """
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id, write=True)

    application = db.get(Application, application_id, with_for_update=True)
    if not application or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )

    job = create_provisioning_job(
        db,
        tenant_id,
        application_id,
        settings.job_max_attempts,
    )
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="provision",
        resource_type="application",
        resource_id=application_id,
        delta={"job_id": job.id},
    )
    response.headers["Location"] = f"/api/v1/tenant/{tenant_id}/jobs/{job.id}"

    return JobAcceptedResponse(
        job_id=job.id,
        application_id=application_id,
        status=JobStatus(job.status),
        created_at=job.created_at,
    )


@router.patch(
    "/{tenant_id}/applications/{application_id}",
    status_code=status.HTTP_200_OK,
    response_model=ApplicationResponse,
)
def update_application(
    tenant_id: UUID4,
    application_id: UUID4,
    payload: ApplicationUpdate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(get_current_principal),
):
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id, write=True)

    application = db.get(Application, application_id)
    if not application or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )

    update_data = payload.model_dump(exclude_unset=True)
    name = update_data.get("name", application.name)
    description = update_data.get("description", application.description)

    for key, value in update_data.items():
        setattr(application, key, value)
    db.commit()
    db.refresh(application)

    try:
        chirpstack.update_application(str(application_id), name, description)
    except ExternalServiceError:
        logger.warning(
            "ChirpStack update failed for application %s; DB already updated",
            application_id,
        )

    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="application",
        resource_id=application_id,
        delta=update_data,
    )
    return application


@router.delete(
    "/{tenant_id}/applications/{application_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_application(
    tenant_id: UUID4,
    application_id: UUID4,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict | None = Depends(get_current_principal),
):
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    ensure_tenant_access(principal, tenant_id, write=True)

    application = db.get(Application, application_id, with_for_update=True)
    if not application or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )

    if get_active_provisioning_job(db, application_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=("Application provisioning is in progress; retry later."),
        )

    if provisioner is not None:
        try:
            provisioner.deprovision(str(application_id))
        except ProvisionerClientError as exc:
            if exc.grpc_code == grpc.StatusCode.UNIMPLEMENTED:
                logger.warning(
                    "DeprovisionApplication unimplemented by provisioner for "
                    "application %s; skipping Docker cleanup",
                    application_id,
                )
            else:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=f"Failed to deprovision application: {exc.message}",
                ) from exc
    else:
        logger.warning(
            "PROVISIONER_GRPC_HOST is not configured; deleting application "
            "%s without removing its container/network",
            application_id,
        )

    try:
        chirpstack.delete_application(str(application_id))
    except ExternalServiceError as exc:
        original = exc.original_error
        code = original.code() if isinstance(original, grpc.RpcError) else None
        if code == grpc.StatusCode.NOT_FOUND:
            logger.warning(
                "Application %s already absent in ChirpStack; continuing",
                application_id,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to delete application in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc

    versions = _credential_versions(db, str(application_id))
    db.delete(application)
    db.commit()
    for version in sorted(versions):
        try:
            rabbitmq.delete_user(
                tenant_user(str(application_id))
                if version == 1
                else tenant_user_version(str(application_id), version)
            )
        except ExternalServiceError:
            logger.warning(
                "Failed to delete RabbitMQ user v%s for application %s; "
                "continuing",
                version,
                application_id,
            )
    if mqtt_admin is not None:
        try:
            if len(versions) == 1 and 1 in versions:
                mqtt_admin.delete_tenant(str(application_id))
            elif hasattr(mqtt_admin, "delete_tenant_all"):
                mqtt_admin.delete_tenant_all(
                    str(application_id), sorted(versions)
                )
            else:
                for version in sorted(versions):
                    mqtt_admin.delete_tenant_version(
                        str(application_id), version
                    )
        except ExternalServiceError:
            logger.warning(
                "Failed to delete Mosquitto user for application %s; "
                "continuing",
                application_id,
            )
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="application",
        resource_id=application_id,
    )
    return None
