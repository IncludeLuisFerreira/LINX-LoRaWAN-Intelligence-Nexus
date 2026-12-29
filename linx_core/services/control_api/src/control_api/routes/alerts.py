from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.plan_catalog import FEATURE_ALERTS
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import AUTH_HEADERS, get_current_principal
from control_api.models import Alert, Rule
from control_api.schemas import AlertResponse
from control_api.services.features import FeatureDisabledError

router = APIRouter(prefix="/api/v1/alerts", tags=["Alert"])

MAX_LIMIT = 200
# Teto do offset. O frontend carrega no máximo MAX_PAGES(=100) páginas de
# PAGE_SIZE(=100) itens, então 10000 cobre a carga completa e barra offset
# abusivo (que forçaria varredura/ordenação cara numa tabela append-only).
MAX_SKIP = 10000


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
    skip: int = Query(default=0, ge=0, le=MAX_SKIP),
    limit: int = Query(default=100, ge=1, le=MAX_LIMIT),
    since: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    """Lista alertas disparados, do mais recente para o mais antigo.

    Sem ``since`` a resposta vem em ``triggered_at DESC`` (histórico). Com
    ``since`` — polling incremental — a ordem é ``triggered_at ASC`` para que o
    ``limit`` corte o lado mais NOVO e o cliente alcance o atraso paginando:
    ordenar DESC com ``limit`` descartaria os eventos intermediários quando a
    janela tiver mais linhas que ``limit``. ``since`` é inclusivo para não
    perder eventos com o mesmo timestamp do cursor.
    """
    if since is not None and since.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="since must include a timezone offset",
        )

    if since is not None:
        order_by = (Alert.triggered_at.asc(), Alert.id.asc())
    else:
        order_by = (Alert.triggered_at.desc(), Alert.id.desc())

    query = (
        select(Alert).join(Rule, Rule.id == Alert.rule_id).order_by(*order_by)
    )

    if principal is not None and principal.get("is_admin") is not True:
        # Escopo por membership em tenant_user, espelhando ``list_tenants``
        # (routes/tenant.py). Não-admin sem vínculo recebe 403; service token
        # (``principal is None``) e admin global veem todos.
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
            if (tenant.modality or "saas") != "infra"
        ]
        if tenants and not saas_ids:
            raise FeatureDisabledError(FEATURE_ALERTS, "infra")
        query = query.where(Rule.tenant_id.in_(saas_ids))

    if since is not None:
        query = query.where(Alert.triggered_at >= since)

    return db.scalars(query.offset(skip).limit(limit)).all()
