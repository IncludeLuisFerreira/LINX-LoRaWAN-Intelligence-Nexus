"""create onboarding_idempotency table (#458)

Revision ID: e458f0a1b2c3
Revises: d0e1f2a3b4c5
Create Date: 2026-12-28

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision: str = "e458f0a1b2c3"
down_revision: Union[str, Sequence[str], None] = "d0e1f2a3b4c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("onboarding_idempotency"):
        return
    op.create_table(
        "onboarding_idempotency",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("scope_key", sa.String(length=128), nullable=False),
        sa.Column("endpoint", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column(
            "response_body",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "scope_key",
            "endpoint",
            "idempotency_key",
            name="uq_onboarding_idempotency_scope",
        ),
    )
    op.create_index(
        "ix_onboarding_idempotency_tenant_created",
        "onboarding_idempotency",
        ["tenant_id", "created_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("onboarding_idempotency"):
        return
    op.drop_index(
        "ix_onboarding_idempotency_tenant_created",
        table_name="onboarding_idempotency",
    )
    op.drop_table("onboarding_idempotency")
