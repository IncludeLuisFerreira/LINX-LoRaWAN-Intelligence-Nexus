import json
import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Response, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.user import User
from linx_shared.schemas.user import InviteCreate, InviteResponse
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from identity_api.authorization import ensure_tenant_access
from identity_api.redis_client import get_redis
from identity_api.security import get_current_principal

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/tenant", tags=["Invites"])

INVITE_TOKEN_TTL = timedelta(hours=48)
INVITE_TOKEN_TTL_SECONDS = int(INVITE_TOKEN_TTL.total_seconds())


def get_tenant_or_404(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
    principal: User | None = Depends(get_current_principal),
) -> Tenant:
    """Busca o tenant do convite e valida o acesso de leitura.

    O lookup vive aqui porque, após a Fase E do #334, o CRUD de tenant
    pertence ao control_api; o identity_api mantém apenas o convite.
    """
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found!"
        )
    ensure_tenant_access(db, principal, tenant.id, write=True)
    return tenant


@router.post(
    "/{tenant_id}/invite",
    status_code=status.HTTP_201_CREATED,
    response_model=InviteResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing credentials"},
        status.HTTP_403_FORBIDDEN: {"description": "Admin required"},
        status.HTTP_404_NOT_FOUND: {"description": "Tenant not found"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Invite service unavailable"
        },
    },
)
def invite_user(
    payload: InviteCreate,
    response: Response,
    tenant: Tenant = Depends(get_tenant_or_404),
    redis: Redis = Depends(get_redis),
) -> InviteResponse:
    token = secrets.token_urlsafe(32)
    stored = json.dumps(
        {
            "tenant_id": str(tenant.id),
            "email": payload.email,
            "role": payload.role,
        }
    )
    try:
        redis.setex(
            f"invite:{token}",
            INVITE_TOKEN_TTL_SECONDS,
            stored,
        )
    except RedisError as exc:
        logger.warning(
            "invite.redis_unavailable tenant_id=%s error=%s",
            tenant.id,
            type(exc).__name__,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invite service unavailable",
        ) from exc

    logger.info("invite.created tenant_id=%s role=%s", tenant.id, payload.role)
    # O corpo carrega um bearer credential: não pode ser cacheado.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return InviteResponse(invite_token=token)
