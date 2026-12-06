"""create rule table

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2026-12-04

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "rule",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("sensor_field", sa.String(length=100), nullable=False),
        sa.Column("operator", sa.String(length=2), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("action_type", sa.String(length=20), nullable=False),
        sa.Column(
            "sync_status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "sync_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("last_sync_error", sa.Text(), nullable=True),
        sa.Column(
            "next_sync_attempt_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "operator IN ('>', '<', '==', '!=')",
            name="ck_rule_operator",
        ),
        sa.CheckConstraint(
            "action_type IN ('downlink', 'telegram', 'email')",
            name="ck_rule_action_type",
        ),
        sa.CheckConstraint(
            "sync_status IN ('pending', 'synced', 'failed')",
            name="ck_rule_sync_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_rule_sync_due",
        "rule",
        ["sync_status", "next_sync_attempt_at"],
    )
    op.create_index(
        "ix_rule_application_id",
        "rule",
        ["application_id"],
    )
    op.create_index(
        "ix_rule_tenant_id",
        "rule",
        ["tenant_id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_rule_tenant_id", table_name="rule")
    op.drop_index("ix_rule_application_id", table_name="rule")
    op.drop_index("ix_rule_sync_due", table_name="rule")
    op.drop_table("rule")
