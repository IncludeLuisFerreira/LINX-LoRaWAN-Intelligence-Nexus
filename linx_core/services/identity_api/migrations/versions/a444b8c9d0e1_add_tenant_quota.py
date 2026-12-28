"""add tenant_quota table (#444)

Revision ID: a444b8c9d0e1
Revises: d3e4f5a6b7c8
Create Date: 2026-12-27 12:00:00.000000

Não insere linhas default: ausência de linha preserva o legado
(``max_device_count``/``max_gateway_count``) e mantém recursos diferidos
(uplinks/downlinks por dia e storage) ilimitados até a Fase 2.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a444b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "d3e4f5a6b7c8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create tenant_quota override table."""
    op.create_table(
        "tenant_quota",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("resource", sa.String(length=50), nullable=False),
        sa.Column(
            "limit",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "resource"),
        sa.CheckConstraint(
            '"limit" >= 0',
            name="ck_tenant_quota_limit_non_negative",
        ),
    )


def downgrade() -> None:
    """Drop tenant_quota override table."""
    op.drop_table("tenant_quota")
