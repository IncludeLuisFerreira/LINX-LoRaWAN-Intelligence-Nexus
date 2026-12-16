"""create downlink_queue table (#96)

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-16

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Cria a fila de retry de downlinks."""
    op.create_table(
        "downlink_queue",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("network_connection_id", sa.UUID(), nullable=True),
        sa.Column("dev_eui", sa.String(length=16), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.Column("f_port", sa.Integer(), nullable=False),
        sa.Column(
            "confirmed",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "attempts", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed')",
            name="ck_downlink_queue_status",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["network_connection_id"],
            ["network_connections.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_downlink_queue_tenant_id",
        "downlink_queue",
        ["tenant_id"],
    )
    op.create_index(
        "ix_downlink_queue_application_id",
        "downlink_queue",
        ["application_id"],
    )
    op.create_index(
        "ix_downlink_queue_status_scheduled_at",
        "downlink_queue",
        ["status", "scheduled_at"],
    )


def downgrade() -> None:
    """Remove a fila de retry de downlinks."""
    op.drop_index(
        "ix_downlink_queue_status_scheduled_at",
        table_name="downlink_queue",
    )
    op.drop_index(
        "ix_downlink_queue_application_id",
        table_name="downlink_queue",
    )
    op.drop_index(
        "ix_downlink_queue_tenant_id",
        table_name="downlink_queue",
    )
    op.drop_table("downlink_queue")
