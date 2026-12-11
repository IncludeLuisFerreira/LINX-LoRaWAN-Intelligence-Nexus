"""Resolução de identidade externa (Cognito/Auth0) para usuários locais.

O provedor externo é a fonte de autenticação, mas a plataforma continua
usando `User`/`Tenant`/`TenantUser` locais e emitindo os próprios access
tokens. Este módulo centraliza a criação/associação de usuário e tenant para
os fluxos federados.
"""

from __future__ import annotations

import secrets

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import ensure_uuid_v4
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from identity_api.chirpstack_client import ChirpStackClient
from identity_api.security import hash_password

_FEDERATED_PROVIDERS = {"cognito": "Cognito", "auth0": "Auth0"}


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


def resolve_federated_identity(
    db: Session,
    claims: dict,
    chirpstack: ChirpStackClient,
    *,
    provider: str,
) -> tuple[User, Tenant | None]:
    """Associa as claims externas a um usuário local (criando se necessário).

    O primeiro login cria o usuário e um tenant inicial no ChirpStack com o
    usuário como admin. Logins seguintes reutilizam o vínculo existente.
    """
    label = _FEDERATED_PROVIDERS.get(provider)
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
        try:
            db.flush()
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
        description = (
            "Tenant criado automaticamente no cadastro Cognito"
            if provider == "cognito"
            else (
                "Tenant criado automaticamente no primeiro login "
                f"({provider})"
            )
        )
        try:
            tenant_id = ensure_uuid_v4(
                chirpstack.create_tenant(name, description)
            )
        except (ExternalServiceError, ValueError) as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Não foi possível criar o tenant no ChirpStack.",
            ) from exc

        tenant = Tenant(
            id=tenant_id,
            name=name,
            description=description,
        )
        db.add(tenant)
        db.add(
            TenantUser(
                tenant_id=tenant.id,
                user_id=user.id,
                is_admin=True,
            )
        )

    db.commit()
    db.refresh(user)
    if tenant is not None:
        db.refresh(tenant)
    return user, tenant
