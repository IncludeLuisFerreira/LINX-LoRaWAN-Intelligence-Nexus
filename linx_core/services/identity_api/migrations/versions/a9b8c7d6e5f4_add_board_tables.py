"""add board tables

Revision ID: a9b8c7d6e5f4
Revises: e7a1b2c3d4f5
Create Date: 2026-12-13 00:00:01.000000

Cria ``board_integrations`` (configuração de saída por aplicação) e
``board_deliveries`` (log/idempotência das tentativas). As colunas espelham
``linx_shared.models`` e ganham ``server_default`` para escritores fora do ORM.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a9b8c7d6e5f4"
down_revision: Union[str, Sequence[str], None] = "e7a1b2c3d4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "board_integrations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("credentials_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "application_id",
            "kind",
            name="uq_board_integrations_application_kind",
        ),
    )
    op.create_index(
        "ix_board_integrations_application_id",
        "board_integrations",
        ["application_id"],
    )
    op.create_index(
        "ix_board_integrations_application_enabled",
        "board_integrations",
        ["application_id", "enabled"],
    )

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


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_board_deliveries_retry_pending",
        table_name="board_deliveries",
    )
    op.drop_index(
        "ix_board_deliveries_integration_created",
        table_name="board_deliveries",
    )
    op.drop_index(
        "ix_board_deliveries_created_at",
        table_name="board_deliveries",
    )
    op.drop_table("board_deliveries")
    op.drop_index(
        "ix_board_integrations_application_enabled",
        table_name="board_integrations",
    )
    op.drop_index(
        "ix_board_integrations_application_id",
        table_name="board_integrations",
    )
    op.drop_table("board_integrations")
