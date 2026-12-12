"""add tenant_user user_id index

Revision ID: c9d0e1f2a3b4
Revises: b2c3d4e5f6a7
Create Date: 2026-12-11

"""

from typing import Sequence, Union

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Indexa a busca de tenants por usuário.

    `tenant_user` tem PK composta (tenant_id, user_id); consultas filtradas só
    por user_id (provisionamento idempotente) caíam em seq scan.
    """
    op.create_index(
        "ix_tenant_user_user_id",
        "tenant_user",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_tenant_user_user_id", table_name="tenant_user")
