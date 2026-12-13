"""create notification_contact and rule_notification_contact

Revision ID: d4e5f6a7b8c9
Revises: c9d0e1f2a3b4
Create Date: 2026-12-13

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "notification_contact",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=True),
        sa.Column("value", sa.String(length=254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "channel IN ('email', 'telegram')",
            name="ck_notification_contact_channel",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "application_id",
            "channel",
            "value",
            name="uq_notification_contact_app_channel_value",
        ),
    )
    op.create_index(
        "ix_notification_contact_tenant_id",
        "notification_contact",
        ["tenant_id"],
    )
    op.create_index(
        "ix_notification_contact_application_id",
        "notification_contact",
        ["application_id"],
    )

    op.create_table(
        "rule_notification_contact",
        sa.Column("rule_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["notification_contact.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["rule.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("rule_id", "contact_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("rule_notification_contact")
    op.drop_index(
        "ix_notification_contact_application_id",
        table_name="notification_contact",
    )
    op.drop_index(
        "ix_notification_contact_tenant_id",
        table_name="notification_contact",
    )
    op.drop_table("notification_contact")
