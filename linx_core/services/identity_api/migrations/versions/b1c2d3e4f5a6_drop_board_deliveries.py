"""drop board deliveries and clear outbound board integrations

Revision ID: b1c2d3e4f5a6
Revises: a9b8c7d6e5f4
Create Date: 2026-12-14 00:00:01.000000

Remove a tabela ``board_deliveries`` do pipeline outbound antigo e preserva as
linhas de ``board_integrations`` como shells desabilitados, sem configuração
nem credenciais antigas. O downgrade recria a estrutura anterior de
``board_deliveries`` (sem restaurar dados apagados).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, Sequence[str], None] = "a9b8c7d6e5f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        "UPDATE board_integrations "
        "SET enabled=false, config='{}'::jsonb, credentials_encrypted=NULL;"
    )
    op.execute("DROP TABLE IF EXISTS board_deliveries;")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        "board_deliveries",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("integration_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "attempts",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.CheckConstraint(
            "status IN ('pending','success','failed','dead')",
            name="ck_board_deliveries_status",
        ),
        sa.ForeignKeyConstraint(
            ["integration_id"],
            ["board_integrations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "integration_id",
            "event_id",
            name="uq_board_deliveries_integration_event",
        ),
    )
    op.create_index(
        "ix_board_deliveries_created_at",
        "board_deliveries",
        ["created_at"],
    )
    op.create_index(
        "ix_board_deliveries_integration_created",
        "board_deliveries",
        ["integration_id", "created_at"],
    )
    op.create_index(
        "ix_board_deliveries_retry_pending",
        "board_deliveries",
        ["status", "next_attempt_at"],
    )
