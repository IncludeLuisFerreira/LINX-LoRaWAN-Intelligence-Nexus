from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.db.base import get_db
from linx_shared.models.tenant_user import TenantUser
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import AUTH_HEADERS, get_current_principal
from control_api.models import Alert, Rule
from control_api.schemas import AlertResponse

router = APIRouter(prefix="/api/v1/alerts", tags=["Alert"])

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


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=list[AlertResponse],
)
def list_alerts(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_LIMIT),
    since: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    """Lista alertas disparados, do mais recente para o mais antigo.

    ``since`` é inclusivo para o polling incremental da tela de alertas não
    perder eventos com o mesmo timestamp do cursor.
    """
    if since is not None and since.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="since must include a timezone offset",
        )

    query = (
        select(Alert)
        .join(Rule, Rule.id == Alert.rule_id)
        .order_by(Alert.triggered_at.desc(), Alert.id.desc())
    )

    if principal is not None and principal.get("is_admin") is not True:
        user_id = _subject_id(principal)
        member_tenants = select(TenantUser.tenant_id).where(
            TenantUser.user_id == user_id
        )
        if db.scalar(member_tenants.limit(1)) is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant access denied",
            )
        query = query.where(Rule.tenant_id.in_(member_tenants))

    if since is not None:
        query = query.where(Alert.triggered_at >= since)

    return db.scalars(query.offset(skip).limit(limit)).all()
