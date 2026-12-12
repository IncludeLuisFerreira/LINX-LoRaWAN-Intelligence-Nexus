"""Seed de usuário administrador para desenvolvimento local.

Cria (ou atualiza) um usuário no banco do ``identity_api`` com a mesma senha
hasheada exigida por ``POST /api/v1/auth/login``. É idempotente: rodar de novo
apenas regrava a senha e garante as flags de admin/ativo.

Uso (dentro do container ``identity_api``):

    python -m identity_api.seed_dev_admin

Configuração (opcional, padrões apenas para desenvolvimento):

    DEV_ADMIN_EMAIL     default ``admin@linx.local``
    DEV_ADMIN_PASSWORD  default ``admin12345``

Nunca use este script em produção; ele aborta quando ``ENVIRONMENT`` é
``production``.
"""

from __future__ import annotations

import os

from linx_shared.db.base import SessionLocal
from linx_shared.models.user import User
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.security import hash_password

DEFAULT_EMAIL = "admin@linx.local"
DEFAULT_PASSWORD = "admin12345"


def seed_dev_admin(session: Session, email: str, password: str) -> User:
    """Cria/atualiza o admin de dev e devolve o usuário persistido."""
    normalized_email = email.strip().lower()
    user = session.scalar(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    password_hash = hash_password(password)

    if user is None:
        user = User(
            email=normalized_email,
            password_hash=password_hash,
            is_admin=True,
            is_active=True,
            email_verified=True,
            note="seed de desenvolvimento local",
        )
        session.add(user)
    else:
        user.password_hash = password_hash
        user.is_admin = True
        user.is_active = True
        user.email_verified = True

    session.commit()
    session.refresh(user)
    return user


def main() -> int:
    if identity_settings.environment == "production":
        raise SystemExit("seed_dev_admin não roda em ENVIRONMENT=production.")

    email = os.environ.get("DEV_ADMIN_EMAIL", DEFAULT_EMAIL).strip()
    password = os.environ.get("DEV_ADMIN_PASSWORD", DEFAULT_PASSWORD)

    if not email or not password:
        raise SystemExit(
            "DEV_ADMIN_EMAIL e DEV_ADMIN_PASSWORD devem ser não vazios."
        )

    with SessionLocal() as session:
        user = seed_dev_admin(session, email, password)

    print(f"Usuário de desenvolvimento pronto: {user.email}")
    print(f"Senha: {password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
