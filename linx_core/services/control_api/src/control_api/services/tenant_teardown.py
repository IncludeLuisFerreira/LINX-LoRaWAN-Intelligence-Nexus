"""Teardown completo de um tenant (#442).

Remove, antes do cascade no banco, os recursos externos de todas as
aplicações do tenant: container/rede (docker_provisioner), aplicação no
ChirpStack, usuário RabbitMQ e client/role Mosquitto. O tenant no ChirpStack
é removido por último. Toda a operação roda em uma única transação com locks
explícitos; falhas externas ou de banco fazem rollback e deixam tenant e
aplicações intactos para retry idempotente.
"""

from __future__ import annotations

import json
import logging
from typing import Any, NoReturn
from uuid import UUID

import grpc
from fastapi import HTTPException, status
from linx_shared.clients.docker_provisioner import (
    DockerProvisionerClient,
    ProvisionerClientError,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.rabbitmq import tenant_user, tenant_user_version
from linx_shared.db.base_class import Base
from linx_shared.logging import get_request_id
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from control_api import redis_client
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.jobs import get_active_provisioning_job
from control_api.models import CredentialRotationState
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.revocation import (
    bump_tenant_version,
    restore_tenant_version,
    tenant_version_snapshot,
)
from control_api.services.audit_service import (
    record_audit,
    system_actor,
)

logger = logging.getLogger(__name__)


class TenantCascadeError(RuntimeError):
    """A cascata no banco deixou linhas órfãs referenciando o tenant."""


def _actor_sub(principal: dict[str, Any] | None) -> str | None:
    if principal is None:
        return None
    raw = principal.get("sub")
    return None if raw is None else str(raw)


def _audit(
    event: str,
    *,
    tenant_id: UUID,
    actor_sub: str | None,
    app_ids: list[UUID],
    failed_dependency: str | None = None,
    failed_app_id: UUID | None = None,
    error: str | None = None,
    error_type: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "event": event,
        "tenant_id": str(tenant_id),
        "actor_sub": actor_sub,
        "request_id": get_request_id(),
        "apps": [str(app_id) for app_id in app_ids],
    }
    if failed_dependency is not None:
        payload["failed_dependency"] = failed_dependency
        payload["failed_app_id"] = (
            None if failed_app_id is None else str(failed_app_id)
        )
    if error is not None:
        payload["error"] = error
    if error_type is not None:
        payload["error_type"] = error_type
    level = (
        logging.INFO
        if event == "tenant.teardown.succeeded"
        else logging.WARNING
    )
    logger.log(
        level,
        json.dumps(payload, ensure_ascii=False, default=str),
        extra={"event": event},
    )


def _abort(
    db: Session,
    *,
    tenant_id: UUID,
    actor_sub: str | None,
    app_ids: list[UUID],
    dependency: str,
    detail: str,
    status_code: int = status.HTTP_502_BAD_GATEWAY,
    failed_app_id: UUID | None = None,
    error: str | None = None,
    error_type: str | None = None,
) -> NoReturn:
    db.rollback()
    _audit(
        "tenant.teardown.failed",
        tenant_id=tenant_id,
        actor_sub=actor_sub,
        app_ids=app_ids,
        failed_dependency=dependency,
        failed_app_id=failed_app_id,
        error=error if error is not None else detail,
        error_type=error_type,
    )
    raise HTTPException(status_code=status_code, detail=detail)


def _is_chirpstack_not_found(exc: ExternalServiceError) -> bool:
    original = exc.original_error
    if not isinstance(original, grpc.RpcError):
        return False
    return original.code() == grpc.StatusCode.NOT_FOUND


def _ensure_cascade_complete(
    db: Session,
    tenant_id: UUID,
    app_ids: list[UUID],
) -> None:
    """Garante que nenhuma FK para tenant/application sobrou após o flush."""
    existing_tables = set(inspect(db.get_bind()).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        for foreign_key in table.foreign_keys:
            target = foreign_key.column.table.name
            if target == "tenant":
                criteria = foreign_key.parent == tenant_id
            elif target == "application" and app_ids:
                criteria = foreign_key.parent.in_(app_ids)
            else:
                continue
            remaining = db.scalar(
                select(func.count()).select_from(table).where(criteria)
            )
            if remaining:
                raise TenantCascadeError(
                    f"{table.name}.{foreign_key.parent.name} still references "
                    f"{target} after cascade ({remaining} rows)"
                )


def _deprovision_application(
    db: Session,
    *,
    tenant_id: UUID,
    actor_sub: str | None,
    app_ids: list[UUID],
    app_id: UUID,
    provisioner: DockerProvisionerClient | None,
    chirpstack: ChirpStackClient,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
) -> None:
    app_key = str(app_id)
    if provisioner is not None:
        try:
            provisioner.deprovision(app_key)
        except ProvisionerClientError as exc:
            if exc.grpc_code == grpc.StatusCode.UNIMPLEMENTED:
                logger.warning(
                    "DeprovisionApplication unimplemented by provisioner for "
                    "application %s; skipping Docker cleanup",
                    app_id,
                )
            elif (
                exc.grpc_code == grpc.StatusCode.NOT_FOUND
                or exc.status_code == 404
            ):
                logger.warning(
                    "Application %s already absent in provisioner; continuing",
                    app_id,
                )
            else:
                _abort(
                    db,
                    tenant_id=tenant_id,
                    actor_sub=actor_sub,
                    app_ids=app_ids,
                    dependency="provisioner",
                    detail=f"Failed to deprovision application: {exc.message}",
                    status_code=exc.status_code,
                    failed_app_id=app_id,
                    error=exc.message,
                    error_type=type(exc).__name__,
                )
    else:
        logger.warning(
            "PROVISIONER_GRPC_HOST is not configured; deleting application "
            "%s without removing its container/network",
            app_id,
        )

    try:
        chirpstack.delete_application(app_key)
    except ExternalServiceError as exc:
        if _is_chirpstack_not_found(exc):
            logger.warning(
                "Application %s already absent in ChirpStack; continuing",
                app_id,
            )
        else:
            _abort(
                db,
                tenant_id=tenant_id,
                actor_sub=actor_sub,
                app_ids=app_ids,
                dependency="chirpstack_application",
                detail=(
                    "Failed to delete application in ChirpStack: "
                    f"{exc.message}"
                ),
                failed_app_id=app_id,
                error=exc.message,
                error_type=type(exc).__name__,
            )

    states = list(
        db.scalars(
            select(CredentialRotationState).where(
                CredentialRotationState.app_id == app_id
            )
        ).all()
    )
    versions: set[int] = {1}
    for state in states:
        if state.current_version:
            versions.add(int(state.current_version))
        if state.previous_version:
            versions.add(int(state.previous_version))

    for version in sorted(versions):
        try:
            user = (
                tenant_user(app_key)
                if version == 1
                else tenant_user_version(app_key, version)
            )
            rabbitmq.delete_user(user)
        except ExternalServiceError as exc:
            _abort(
                db,
                tenant_id=tenant_id,
                actor_sub=actor_sub,
                app_ids=app_ids,
                dependency="rabbitmq",
                detail=(
                    "Failed to delete RabbitMQ user for application "
                    f"{app_id}: {exc.message}"
                ),
                failed_app_id=app_id,
                error=exc.message,
                error_type=type(exc).__name__,
            )

    if mqtt_admin is None:
        logger.warning(
            "Mosquitto admin não configurado; pulando limpeza MQTT da "
            "aplicação %s",
            app_id,
        )
        return
    try:
        if len(versions) == 1 and 1 in versions:
            mqtt_admin.delete_tenant(app_key)
        elif hasattr(mqtt_admin, "delete_tenant_all"):
            mqtt_admin.delete_tenant_all(app_key, sorted(versions))
        else:
            for version in sorted(versions):
                mqtt_admin.delete_tenant_version(app_key, version)
    except ExternalServiceError as exc:
        _abort(
            db,
            tenant_id=tenant_id,
            actor_sub=actor_sub,
            app_ids=app_ids,
            dependency="mosquitto",
            detail=(
                f"Failed to delete MQTT tenant for application {app_id}: "
                f"{exc.message}"
            ),
            failed_app_id=app_id,
            error=exc.message,
            error_type=type(exc).__name__,
        )


def teardown_tenant(
    *,
    db: Session,
    tenant_id: UUID,
    chirpstack: ChirpStackClient,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    provisioner: DockerProvisionerClient | None,
    principal: dict[str, Any] | None,
) -> None:
    """Deprovisiona aplicações e remove o tenant em uma única transação."""
    tenant = db.scalars(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update()
    ).one_or_none()
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )

    try:
        ensure_tenant_access(principal, tenant.id, write=True)
    except HTTPException:
        db.rollback()
        raise

    member_ids = list(
        db.scalars(
            select(TenantUser.user_id).where(TenantUser.tenant_id == tenant.id)
        ).all()
    )

    apps = list(
        db.scalars(
            select(Application)
            .where(Application.tenant_id == tenant.id)
            .order_by(Application.created_at, Application.id)
            .with_for_update()
        ).all()
    )
    app_ids = [app.id for app in apps]
    actor_sub = _actor_sub(principal)

    for app in apps:
        if get_active_provisioning_job(db, app.id) is not None:
            db.rollback()
            _audit(
                "tenant.teardown.blocked",
                tenant_id=tenant.id,
                actor_sub=actor_sub,
                app_ids=app_ids,
                failed_dependency="active_provisioning_job",
                failed_app_id=app.id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Application provisioning is in progress; retry later."
                ),
            )

    # Redis indisponível aborta ANTES de qualquer efeito externo. Bumps são
    # compensados em qualquer falha até o commit (sem bump órfão, #446).
    client = redis_client.get_auth_redis()
    bumped: list[tuple[UUID, int, Any]] = []

    def _restore_bumped() -> None:
        for member_id, new_version, previous_raw in bumped:
            restore_tenant_version(
                client,
                member_id,
                tenant.id,
                expected=new_version,
                previous_raw=previous_raw,
            )

    try:
        for member_id in member_ids:
            previous_raw = tenant_version_snapshot(
                client, member_id, tenant.id
            )
            new_version = bump_tenant_version(client, member_id, tenant.id)
            bumped.append((member_id, new_version, previous_raw))
    except Exception:
        db.rollback()
        _restore_bumped()
        raise

    try:
        for app in apps:
            _deprovision_application(
                db,
                tenant_id=tenant.id,
                actor_sub=actor_sub,
                app_ids=app_ids,
                app_id=app.id,
                provisioner=provisioner,
                chirpstack=chirpstack,
                rabbitmq=rabbitmq,
                mqtt_admin=mqtt_admin,
            )

        try:
            chirpstack.delete_tenant(str(tenant.id))
        except ExternalServiceError as exc:
            if _is_chirpstack_not_found(exc):
                logger.warning(
                    "Tenant %s already absent in ChirpStack; continuing",
                    tenant.id,
                )
            else:
                _abort(
                    db,
                    tenant_id=tenant.id,
                    actor_sub=actor_sub,
                    app_ids=app_ids,
                    dependency="chirpstack_tenant",
                    detail=(
                        "Failed to delete tenant in ChirpStack: "
                        f"{exc.message}"
                    ),
                    error=exc.message,
                    error_type=type(exc).__name__,
                )

        try:
            db.delete(tenant)
            db.flush()
            _ensure_cascade_complete(db, tenant.id, app_ids)
            db.commit()
        except Exception as exc:  # noqa: BLE001 - rollback em qualquer falha
            db.rollback()
            _audit(
                "tenant.teardown.failed",
                tenant_id=tenant.id,
                actor_sub=actor_sub,
                app_ids=app_ids,
                failed_dependency="database",
                error=str(exc),
                error_type=type(exc).__name__,
            )
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to delete tenant!",
            ) from exc
    except Exception:
        _restore_bumped()
        raise

    _audit(
        "tenant.teardown.succeeded",
        tenant_id=tenant.id,
        actor_sub=actor_sub,
        app_ids=app_ids,
    )
    record_audit(
        tenant_id=tenant.id,
        actor=system_actor("tenant-teardown"),
        action="delete",
        resource_type="tenant",
        resource_id=tenant.id,
        delta={"apps": [str(app_id) for app_id in app_ids]},
    )
