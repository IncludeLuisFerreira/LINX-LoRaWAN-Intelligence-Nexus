"""Resolução de identidade federada (Auth0) para usuários locais.

O provedor externo é a fonte de autenticação, mas a plataforma continua
usando `User`/`Tenant`/`TenantUser` locais e emitindo os próprios access
tokens. Este módulo centraliza a criação/associação de usuário e o
provisionamento do tenant inicial via `control_api` (que é o dono do domínio,
conforme o ADR 0002).
"""

from __future__ import annotations

import logging
import secrets
from uuid import UUID

import httpx
from fastapi import HTTPException, status
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from identity_api.config import settings
from identity_api.security import _configured_service_token, hash_password

logger = logging.getLogger(__name__)

_PROVIDER_LABELS = {"auth0": "Auth0"}


def _find_user(db: Session, email: str) -> User | None:
    return db.scalars(
        select(User).where(func.lower(User.email) == email.lower())
    ).first()


def _find_tenant(db: Session, user: User) -> Tenant | None:
    return db.scalars(
        select(Tenant)
        .join(TenantUser, TenantUser.tenant_id == Tenant.id)
        .where(TenantUser.user_id == user.id)
        .order_by(Tenant.created_at, Tenant.id)
    ).first()


def _claims_email(claims: dict, *, label: str) -> str:
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{label} não retornou um e-mail válido.",
        )
    email_verified = claims.get("email_verified")
    if email_verified not in (True, "true"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"O e-mail do {label} não está verificado.",
        )
    return email


def _provision_tenant(user_id: UUID, name: str, description: str) -> UUID:
    """Cria o tenant inicial no `control_api` (dono do domínio)."""
    url = f"{settings.control_api_url.rstrip('/')}/api/v1/tenant/provision"
    headers = {"X-Service-Token": _configured_service_token()}
    last_timeout: httpx.TimeoutException | None = None
    for attempt in range(2):
        try:
            response = httpx.post(
                url,
                json={
                    "user_id": str(user_id),
                    "name": name,
                    "description": description,
                },
                headers=headers,
                timeout=settings.control_api_timeout_seconds,
            )
            response.raise_for_status()
            return UUID(response.json()["id"])
        except httpx.TimeoutException as exc:
            last_timeout = exc
            if attempt == 0:
                logger.warning(
                    "auth0.tenant_provision_timeout user=%s; retrying",
                    user_id,
                )
                continue
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            logger.error(
                "auth0.tenant_provision_failed user=%s",
                user_id,
                exc_info=exc,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Não foi possível provisionar o tenant.",
            ) from exc

    if last_timeout is None:  # pragma: no cover - defensivo
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível provisionar o tenant.",
        )
    logger.error(
        "auth0.tenant_provision_failed user=%s",
        user_id,
        exc_info=last_timeout,
    )
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Não foi possível provisionar o tenant.",
    ) from last_timeout


def resolve_federated_identity(
    db: Session,
    claims: dict,
    *,
    provider: str,
) -> tuple[User, Tenant | None]:
    """Associa as claims externas a um usuário local (criando se necessário).

    O primeiro login cria o usuário e provisiona um tenant inicial no
    `control_api`, com o usuário como admin. Logins seguintes reutilizam o
    vínculo existente.
    """
    label = _PROVIDER_LABELS.get(provider)
    if label is None:
        raise ValueError(f"unsupported federated provider: {provider}")

    email = _claims_email(claims, label=label)
    user = _find_user(db, email)
    if user is None:
        user = User(
            email=email,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            email_verified=True,
            note=provider,
        )
        db.add(user)
        # O commit é necessário para o control_api enxergar o usuário na
        # chamada de provisionamento. Se falhar, o usuário fica sem tenant;
        # o próximo login tenta de novo (provisão idempotente).
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            user = _find_user(db, email)
            if user is None:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Não foi possível criar o usuário.",
                ) from None

    tenant = _find_tenant(db, user)
    if tenant is None:
        local_part = email.split("@", 1)[0]
        name = f"Workspace {local_part}"[:100]
        user_id = user.id
        # Não mantenha a conexão do banco aberta durante o HTTP para o
        # control_api (que pode levar até o timeout + retry).
        db.close()
        tenant_id = _provision_tenant(
            user_id,
            name,
            "Tenant criado automaticamente no primeiro login (auth0)",
        )
        tenant = db.get(Tenant, tenant_id)
        if tenant is None:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Tenant provisionado não foi encontrado.",
            )
        # `db.close()` expurgou o usuário; recarrega antes do refresh final.
        user = db.get(User, user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Usuário provisionado não foi encontrado.",
            )

    db.refresh(user)
    return user, tenant
