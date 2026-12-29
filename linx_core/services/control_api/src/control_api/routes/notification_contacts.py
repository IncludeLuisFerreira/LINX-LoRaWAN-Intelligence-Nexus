import re
from uuid import UUID

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.models import NotificationContact
from control_api.schemas import (
    NotificationContactCreate,
    NotificationContactResponse,
    NotificationContactUpdate,
)
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.features import require_tenant_feature
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.plan_catalog import FEATURE_NOTIFICATION_CONTACTS

router = APIRouter(prefix="/api/v1", tags=["NotificationContact"])
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _get_application(db: Session, app_id: UUID) -> Application:
    application = db.get(Application, app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return application


def _conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Notification contact already exists",
    )


@router.get(
    "/applications/{app_id}/notification-contacts",
    response_model=list[NotificationContactResponse],
)
def list_notification_contacts(
    app_id: UUID,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    application = _get_application(db, app_id)
    ensure_tenant_access(principal, application.tenant_id)
    require_tenant_feature(
        db.get(Tenant, application.tenant_id),
        FEATURE_NOTIFICATION_CONTACTS,
    )
    return db.scalars(
        select(NotificationContact)
        .where(NotificationContact.application_id == app_id)
        .order_by(NotificationContact.created_at)
    ).all()


@router.post(
    "/applications/{app_id}/notification-contacts",
    status_code=status.HTTP_201_CREATED,
    response_model=NotificationContactResponse,
)
def create_notification_contact(
    app_id: UUID,
    payload: NotificationContactCreate,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    application = _get_application(db, app_id)
    ensure_tenant_access(principal, application.tenant_id, write=True)
    require_tenant_feature(
        db.get(Tenant, application.tenant_id),
        FEATURE_NOTIFICATION_CONTACTS,
    )
    contact = NotificationContact(
        tenant_id=application.tenant_id,
        application_id=application.id,
        channel=payload.channel,
        label=payload.label,
        value=payload.value,
    )
    db.add(contact)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _conflict() from None
    db.refresh(contact)
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="notification_contact",
        resource_id=contact.id,
        delta={
            "application_id": str(application.id),
            "channel": contact.channel,
            "label": contact.label,
        },
    )
    return contact


@router.patch(
    "/applications/{app_id}/notification-contacts/{contact_id}",
    response_model=NotificationContactResponse,
)
def update_notification_contact(
    app_id: UUID,
    contact_id: UUID,
    payload: NotificationContactUpdate,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
):
    application = _get_application(db, app_id)
    ensure_tenant_access(principal, application.tenant_id, write=True)
    require_tenant_feature(
        db.get(Tenant, application.tenant_id),
        FEATURE_NOTIFICATION_CONTACTS,
    )
    contact = db.get(NotificationContact, contact_id)
    if contact is None or contact.application_id != application.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification contact not found!",
        )
    if payload.value is not None:
        if contact.channel == "email" and not _EMAIL_RE.match(payload.value):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="value must be a valid email",
            )
        contact.value = payload.value
    if payload.label is not None:
        contact.label = payload.label
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _conflict() from None
    db.refresh(contact)
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="notification_contact",
        resource_id=contact.id,
        delta={"channel": contact.channel, "label": contact.label},
    )
    return contact


@router.delete(
    "/applications/{app_id}/notification-contacts/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_notification_contact(
    app_id: UUID,
    contact_id: UUID,
    db: Session = Depends(get_db),
    principal: dict | None = Depends(get_current_principal),
) -> None:
    application = _get_application(db, app_id)
    ensure_tenant_access(principal, application.tenant_id, write=True)
    require_tenant_feature(
        db.get(Tenant, application.tenant_id),
        FEATURE_NOTIFICATION_CONTACTS,
    )
    contact = db.get(NotificationContact, contact_id)
    if contact is None or contact.application_id != application.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification contact not found!",
        )
    db.delete(contact)
    db.commit()
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="notification_contact",
        resource_id=contact_id,
        delta={"application_id": str(application.id)},
    )
