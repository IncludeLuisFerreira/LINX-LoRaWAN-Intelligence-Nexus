import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from controle_api.auth import require_access_token
from controle_api.dependencies import get_rule_sync_service
from controle_api.models import Rule
from controle_api.schemas import RuleCreate, RuleResponse
from controle_api.sync import RuleSyncService

router = APIRouter(prefix="/api/v1/rules", tags=["Rule"])
logger = logging.getLogger(__name__)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RuleResponse,
)
def create_rule(
    payload: RuleCreate,
    _claims: dict[str, Any] = Depends(require_access_token),
    db: Session = Depends(get_db),
    sync_service: RuleSyncService = Depends(get_rule_sync_service),
) -> Rule:
    application = db.get(Application, payload.application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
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

    try:
        if sync_service.claim_rule(rule.id, db):
            return sync_service.sync_rule(rule.id, db)
    except Exception:
        logger.exception("rule sync crashed rule_id=%s", rule.id)
        db.rollback()

    db.refresh(rule)
    return rule
