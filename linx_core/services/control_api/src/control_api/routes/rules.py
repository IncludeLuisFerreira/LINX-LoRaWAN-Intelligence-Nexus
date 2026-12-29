import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.plan_catalog import (
    FEATURE_RULES,
    feature_enabled,
    resolve_modality,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import (
    AUTH_HEADERS,
    get_current_principal,
    require_access_token,
)
from control_api.authorization import ensure_tenant_access
from control_api.dependencies import get_rule_sync_service
from control_api.models import NotificationContact, Rule, RuleDeletion
from control_api.schemas import RuleCreate, RuleResponse, RuleUpdate
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.features import (
    FeatureDisabledError,
    require_tenant_feature,
)
from control_api.sync import RuleSyncService

router = APIRouter(prefix="/api/v1/rules", tags=["Rule"])
logger = logging.getLogger(__name__)

MAX_LIMIT = 200


def _subject_id(principal: dict[str, Any]) -> UUID:
    """Extrai o ``sub`` do JWT; 401 se estiver ausente ou inválido."""
    try:
        return UUID(str(principal.get("sub")))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers=AUTH_HEADERS,
        ) from exc


def _resolve_contacts(
    db: Session,
    application_id: UUID,
    contact_ids: list[UUID],
) -> list[NotificationContact]:
    """Resolve contatos da aplicação; 422 se algum não pertencer a ela."""
    unique = list(dict.fromkeys(contact_ids))
    if not unique:
        return []
    contacts = db.scalars(
        select(NotificationContact).where(
            NotificationContact.id.in_(unique),
            NotificationContact.application_id == application_id,
        )
    ).all()
    if len(contacts) != len(unique):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="notification contacts do not belong to the application",
        )
    return list(contacts)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=list[RuleResponse],
)
def list_rules(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_LIMIT),
    application_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> list[Rule]:
    """Lista regras do tenant do usuário (mais recentes primeiro).

    Não-admin vê apenas os tenants de que é membro (``tenant_user``),
    espelhando ``list_alerts``. Service token (``principal is None``) e admin
    global veem todas as regras.
    """
    query = select(Rule).order_by(Rule.created_at.desc(), Rule.id.desc())

    if application_id is not None:
        query = query.where(Rule.application_id == application_id)
        if principal is not None:
            app = db.get(Application, application_id)
            if app is not None:
                require_tenant_feature(
                    db.get(Tenant, app.tenant_id), FEATURE_RULES
                )

    if principal is not None and principal.get("is_admin") is not True:
        user_id = _subject_id(principal)
        tenant_ids = db.scalars(
            select(TenantUser.tenant_id).where(TenantUser.user_id == user_id)
        ).all()
        if not tenant_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant access denied",
            )
        tenants = db.scalars(
            select(Tenant).where(Tenant.id.in_(tenant_ids))
        ).all()
        saas_ids = [
            tenant.id
            for tenant in tenants
            if feature_enabled(resolve_modality(tenant), FEATURE_RULES)
        ]
        if tenants and not saas_ids:
            raise FeatureDisabledError(FEATURE_RULES, "infra")
        query = query.where(Rule.tenant_id.in_(saas_ids))

    return list(db.scalars(query.offset(skip).limit(limit)).all())


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RuleResponse,
)
def create_rule(
    payload: RuleCreate,
    principal: dict[str, Any] = Depends(require_access_token),
    db: Session = Depends(get_db),
    sync_service: RuleSyncService = Depends(get_rule_sync_service),
) -> Rule:
    application = db.get(Application, payload.application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )

    ensure_tenant_access(principal, application.tenant_id, write=True)
    require_tenant_feature(
        db.get(Tenant, application.tenant_id), FEATURE_RULES
    )

    if (
        payload.tenant_id is not None
        and payload.tenant_id != application.tenant_id
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="tenant_id does not match the application tenant",
        )

    rule = Rule(
        tenant_id=application.tenant_id,
        application_id=application.id,
        sensor_field=payload.sensor_field,
        operator=payload.operator,
        threshold=payload.threshold,
        action_type=payload.action_type,
    )
    rule.notification_contacts = _resolve_contacts(
        db, application.id, payload.notification_contact_ids
    )
    db.add(rule)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist rule!",
        ) from None
    db.refresh(rule)

    delta = {
        "application_id": str(rule.application_id),
        "sensor_field": rule.sensor_field,
        "operator": rule.operator,
        "action_type": rule.action_type,
    }
    try:
        if sync_service.claim_rule(rule.id, db):
            synced = sync_service.sync_rule(rule.id, db)
            record_audit(
                tenant_id=rule.tenant_id,
                actor=actor_from_principal(principal),
                action="create",
                resource_type="rule",
                resource_id=rule.id,
                delta=delta,
            )
            return synced
    except Exception:
        logger.exception("rule sync crashed rule_id=%s", rule.id)
        db.rollback()

    db.refresh(rule)
    record_audit(
        tenant_id=rule.tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="rule",
        resource_id=rule.id,
        delta=delta,
    )
    return rule


def _ensure_rule_access(
    db: Session, principal: dict[str, Any] | None, rule: Rule
) -> None:
    """403 se o usuário não-admin não for membro do tenant da regra."""
    if principal is None or principal.get("is_admin") is True:
        return
    member = db.scalar(
        select(TenantUser).where(
            TenantUser.user_id == _subject_id(principal),
            TenantUser.tenant_id == rule.tenant_id,
        )
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant access denied",
        )


@router.patch(
    "/{rule_id}",
    status_code=status.HTTP_200_OK,
    response_model=RuleResponse,
)
def update_rule(
    rule_id: UUID,
    payload: RuleUpdate,
    db: Session = Depends(get_db),
    sync_service: RuleSyncService = Depends(get_rule_sync_service),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> Rule:
    rule = db.get(Rule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Rule not found!",
        )
    _ensure_rule_access(db, principal, rule)
    require_tenant_feature(db.get(Tenant, rule.tenant_id), FEATURE_RULES)

    for field, value in payload.model_dump(exclude_unset=True).items():
        if field == "notification_contact_ids" or value is None:
            continue
        setattr(rule, field, value)

    if "notification_contact_ids" in payload.model_fields_set:
        rule.notification_contacts = _resolve_contacts(
            db, rule.application_id, payload.notification_contact_ids or []
        )

    # Reenfileira o sync: a regra mudou e o agente da aplicação precisa da
    # versão nova (mesmo fluxo claim/sync do POST).
    rule.sync_status = "pending"
    rule.sync_attempts = 0
    rule.last_sync_error = None
    rule.next_sync_attempt_at = None

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist rule!",
        ) from None
    db.refresh(rule)

    changed = payload.model_dump(exclude_unset=True)
    try:
        if sync_service.claim_rule(rule.id, db):
            synced = sync_service.sync_rule(rule.id, db)
            record_audit(
                tenant_id=rule.tenant_id,
                actor=actor_from_principal(principal),
                action="update",
                resource_type="rule",
                resource_id=rule.id,
                delta=changed,
            )
            return synced
    except Exception:
        logger.exception("rule sync crashed rule_id=%s", rule.id)
        db.rollback()

    db.refresh(rule)
    record_audit(
        tenant_id=rule.tenant_id,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="rule",
        resource_id=rule.id,
        delta=changed,
    )
    return rule


@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_rule(
    rule_id: UUID,
    db: Session = Depends(get_db),
    sync_service: RuleSyncService = Depends(get_rule_sync_service),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> None:
    """Remove a regra e replica a exclusão ao tenant (#418).

    A remoção local é imediata (alertas em cascade). O ``DeleteRule`` no
    agente remoto é best-effort: se falhar, a exclusão fica no outbox
    ``rule_deletion`` e o worker de sync tenta novamente.
    """
    # Serializa com sync_rule (que segura a linha durante o SyncRule):
    # exclusão só envia DeleteRule depois que qualquer SyncRule em voo acabou.
    rule = db.get(Rule, rule_id, with_for_update=True)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Rule not found!",
        )
    _ensure_rule_access(db, principal, rule)
    require_tenant_feature(db.get(Tenant, rule.tenant_id), FEATURE_RULES)

    tenant_id = rule.tenant_id
    application_id = rule.application_id
    deletion = RuleDeletion(
        rule_id=rule_id,
        tenant_id=tenant_id,
        application_id=application_id,
    )
    db.add(deletion)
    db.delete(rule)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete rule!",
        ) from None

    try:
        if sync_service.claim_deletion(deletion.id, db):
            sync_service.sync_deletion(deletion.id, db)
    except Exception:
        logger.exception("rule deletion sync crashed rule_id=%s", rule_id)
        db.rollback()

    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="rule",
        resource_id=rule_id,
        delta={"application_id": str(application_id)},
    )
    logger.info("rule deleted rule_id=%s", rule_id)
