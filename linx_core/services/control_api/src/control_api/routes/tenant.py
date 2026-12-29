import logging
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from linx_shared.clients.docker_provisioner import DockerProvisionerClient
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4, ensure_uuid_v4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.plan_catalog import (
    normalize_modality,
    normalize_plan,
)
from linx_shared.retention_plan import resolve_tags_plan
from linx_shared.schemas.tenant import (
    TenantCreate,
    TenantProvision,
    TenantResponse,
    TenantUpdate,
)
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import (
    AUTH_HEADERS,
    get_current_principal,
    require_service_token,
)
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import (
    get_chirpstack_client,
    get_docker_provisioner_client,
    get_mqtt_admin_client,
    get_rabbitmq_client,
)
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.tenant_teardown import teardown_tenant

router = APIRouter(prefix="/api/v1/tenant", tags=["Tenant"])

logger = logging.getLogger(__name__)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


def _subject_id(principal: dict[str, Any] | None) -> UUID | None:
    """Extrai o ``sub`` do JWT; ``None`` para token de serviço."""
    if principal is None:
        return None
    raw_sub = principal.get("sub")
    try:
        return UUID(str(raw_sub))
    except (TypeError, ValueError) as exc:
        raise _unauthorized() from exc


def _delete_tenant_best_effort(
    chirpstack: ChirpStackClient, tenant_id: str
) -> None:
    try:
        chirpstack.delete_tenant(tenant_id)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete tenant %s in ChirpStack; continuing", tenant_id
        )


def _user_tenant(db: Session, user_id: UUID) -> Tenant | None:
    return db.scalars(
        select(Tenant)
        .join(TenantUser, TenantUser.tenant_id == Tenant.id)
        .where(TenantUser.user_id == user_id)
        .order_by(Tenant.created_at, Tenant.id)
    ).first()


def _create_chirpstack_tenant(
    chirpstack: ChirpStackClient, name: str, description: str
) -> str:
    try:
        return chirpstack.create_tenant(name, description)
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to create tenant in ChirpStack: {exc.message}",
        ) from exc


def _persist_tenant(
    db: Session,
    chirpstack: ChirpStackClient,
    chirpstack_tenant_id: str,
    name: str,
    description: str,
    owner_user_id: UUID | None = None,
    *,
    modality: str = "saas",
    plan: str = "free",
) -> Tenant:
    try:
        tenant_uuid = ensure_uuid_v4(chirpstack_tenant_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "ChirpStack returned invalid tenant ID: "
                f"{chirpstack_tenant_id}"
            ),
        )

    new_tenant = Tenant(
        id=tenant_uuid,
        name=name,
        description=description,
        modality=modality,
        plan=plan,
        tags={"plan": plan} if plan else {},
    )
    db.add(new_tenant)
    if owner_user_id is not None:
        db.add(
            TenantUser(
                tenant_id=new_tenant.id,
                user_id=owner_user_id,
                is_admin=True,
            )
        )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        _delete_tenant_best_effort(chirpstack, chirpstack_tenant_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist tenant!",
        ) from None
    db.refresh(new_tenant)
    return new_tenant


def _create_tenant_record(
    db: Session,
    chirpstack: ChirpStackClient,
    name: str,
    description: str,
    owner_user_id: UUID | None = None,
    *,
    modality: str = "saas",
    plan: str = "free",
) -> Tenant:
    chirpstack_tenant_id = _create_chirpstack_tenant(
        chirpstack, name, description
    )
    return _persist_tenant(
        db,
        chirpstack,
        chirpstack_tenant_id,
        name,
        description,
        owner_user_id,
        modality=modality,
        plan=plan,
    )


def _provision_tenant_record(
    db: Session,
    chirpstack: ChirpStackClient,
    user_id: UUID,
    name: str,
    description: str,
    *,
    modality: str = "saas",
    plan: str = "free",
) -> tuple[Tenant, bool]:
    """Cria tenant + membership admin de forma idempotente.

    Devolve ``(tenant, already_existed)``. O I/O do ChirpStack acontece fora
    de qualquer transação/lock; o advisory lock só serializa o re-check e o
    insert, evitando duplicar o workspace em callbacks concorrentes.
    """
    existing = _user_tenant(db, user_id)
    if existing is not None:
        return existing, True

    # Libera a conexão antes do I/O gRPC: nenhum lock fica retido durante a
    # chamada ao ChirpStack.
    db.rollback()

    chirpstack_tenant_id = _create_chirpstack_tenant(
        chirpstack, name, description
    )

    db.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 0))
        )
    )
    existing = _user_tenant(db, user_id)
    if existing is not None:
        # Outro request venceu a corrida enquanto este criava o tenant no
        # ChirpStack. Libera o lock e compensa o tenant externo duplicado.
        db.commit()
        _delete_tenant_best_effort(chirpstack, chirpstack_tenant_id)
        return existing, True

    tenant = _persist_tenant(
        db,
        chirpstack,
        chirpstack_tenant_id,
        name,
        description,
        user_id,
        modality=modality,
        plan=plan,
    )
    return tenant, False


def get_tenant_or_404(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> Tenant:
    """Busca um tenant e valida o acesso de leitura do principal."""
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found!"
        )
    ensure_tenant_access(principal, tenant.id)
    return tenant


@router.post(
    "/", status_code=status.HTTP_201_CREATED, response_model=TenantResponse
)
def create_tenant(
    payload: TenantCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    # Valida o ``sub`` antes de criar no ChirpStack para não deixar tenant
    # órfão no serviço externo se o token for inválido.
    user_id = _subject_id(principal) if principal is not None else None
    owner_user_id = (
        user_id if user_id is not None and db.get(User, user_id) else None
    )
    new_tenant = _create_tenant_record(
        db,
        chirpstack,
        payload.name,
        payload.description,
        owner_user_id,
        modality=payload.modality,
        plan=payload.plan,
    )

    record_audit(
        tenant_id=new_tenant.id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="tenant",
        resource_id=new_tenant.id,
        delta={
            "name": new_tenant.name,
            "description": new_tenant.description,
            "modality": new_tenant.modality,
            "plan": new_tenant.plan,
        },
    )
    response.headers["Location"] = str(
        request.url_for("get_tenant", tenant_id=new_tenant.id)
    )
    return new_tenant


@router.post(
    "/provision",
    status_code=status.HTTP_201_CREATED,
    response_model=TenantResponse,
    responses={status.HTTP_200_OK: {"model": TenantResponse}},
    dependencies=[Depends(require_service_token)],
)
def provision_tenant(
    payload: TenantProvision,
    response: Response,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
):
    """Provisiona o workspace inicial de um usuário recém-criado.

    Chamado pelo ``identity_api`` com ``X-Service-Token`` no signup Cognito.
    Idempotente: se o usuário já tem vínculo, devolve o primeiro tenant.
    """
    user = db.get(User, payload.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found!",
        )
    tenant, already_existed = _provision_tenant_record(
        db,
        chirpstack,
        user.id,
        payload.name,
        payload.description,
        modality=payload.modality,
        plan=payload.plan,
    )
    if already_existed:
        response.status_code = status.HTTP_200_OK
    else:
        record_audit(
            tenant_id=tenant.id,
            actor=actor_from_principal(None),
            action="provision",
            resource_type="tenant",
            resource_id=tenant.id,
            delta={"user_id": user.id, "name": tenant.name},
        )
    return tenant


@router.get(
    "", status_code=status.HTTP_200_OK, response_model=list[TenantResponse]
)
def list_tenants(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    query = select(Tenant).order_by(Tenant.created_at, Tenant.id)
    if principal is not None and principal.get("is_admin") is not True:
        # Não-admin só enxerga tenants em que possui vínculo; admin global e
        # token de serviço continuam vendo todos.
        user_id = _subject_id(principal)
        query = query.join(
            TenantUser, TenantUser.tenant_id == Tenant.id
        ).where(TenantUser.user_id == user_id)
    tenants = db.scalars(query.offset(skip).limit(limit)).all()
    return tenants


@router.get(
    "/{tenant_id}",
    status_code=status.HTTP_200_OK,
    response_model=TenantResponse,
)
def get_tenant(tenant: Tenant = Depends(get_tenant_or_404)):
    return tenant


@router.patch(
    "/{tenant_id}",
    status_code=status.HTTP_200_OK,
    response_model=TenantResponse,
)
def update_tenant(
    payload: TenantUpdate,
    tenant: Tenant = Depends(get_tenant_or_404),
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    ensure_tenant_access(principal, tenant.id, write=True)
    update_data = payload.model_dump(exclude_unset=True)
    name = update_data.get("name", tenant.name)
    description = update_data.get("description", tenant.description)
    previous_plan = resolve_tags_plan(tenant.tags)
    if update_data.get("modality") is not None:
        normalized_modality = normalize_modality(update_data["modality"])
        if normalized_modality is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="modality must be saas or infra",
            )
        update_data["modality"] = normalized_modality
    normalized_plan: str | None = None
    if update_data.get("plan") is not None:
        normalized_plan = normalize_plan(update_data["plan"])
        if normalized_plan is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="plan must be free, standard or pro",
            )
        update_data["plan"] = normalized_plan

    tags_update = update_data.get("tags")
    if normalized_plan is not None or tags_update is not None:
        merged_tags = dict(tenant.tags or {})
        if tags_update is not None:
            merged_tags.update(tags_update)
            if "plan" in tags_update:
                tag_plan = normalize_plan(tags_update["plan"], fallback=None)
                if tag_plan is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="tags.plan must be free, standard or pro",
                    )
                if normalized_plan is None:
                    normalized_plan = tag_plan
                    update_data["plan"] = tag_plan
                merged_tags["plan"] = tag_plan
        if normalized_plan is not None:
            merged_tags["plan"] = normalized_plan
        update_data["tags"] = merged_tags

    for key, value in update_data.items():
        setattr(tenant, key, value)
    if "tags" in update_data:
        synced_plan = resolve_tags_plan(tenant.tags)
        if synced_plan is not None:
            tenant.plan = synced_plan
    db.commit()
    db.refresh(tenant)

    new_plan = resolve_tags_plan(tenant.tags)
    if new_plan != previous_plan:
        # O edge sincroniza o plano periodicamente via endpoint interno; aqui
        # apenas registramos a transição (sem auditoria nesta issue).
        logger.info(
            "tenant %s retention plan changed: %s -> %s",
            tenant.id,
            previous_plan,
            new_plan,
        )

    try:
        chirpstack.update_tenant(str(tenant.id), name, description)
    except ExternalServiceError:
        logger.warning(
            "ChirpStack update failed for tenant %s; DB already updated",
            tenant.id,
        )

    record_audit(
        tenant_id=tenant.id,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="tenant",
        resource_id=tenant.id,
        delta=update_data,
        allowed_delta_fields=("name", "description", "modality", "plan"),
    )
    return tenant


@router.delete("/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tenant(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    provisioner: DockerProvisionerClient | None = Depends(
        get_docker_provisioner_client
    ),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    teardown_tenant(
        db=db,
        tenant_id=tenant_id,
        chirpstack=chirpstack,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
        provisioner=provisioner,
        principal=principal,
    )
    return None
