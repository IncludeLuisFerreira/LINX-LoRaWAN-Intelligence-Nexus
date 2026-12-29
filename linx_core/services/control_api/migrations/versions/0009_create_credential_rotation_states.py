"""create credential_rotation_states table (#451)

Revision ID: d0e1f2a3b4c5
Revises: b8c9d0e1f2a3
Create Date: 2026-12-28

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "d0e1f2a3b4c5"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("credential_rotation_states"):
        return
    op.create_table(
        "credential_rotation_states",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("app_id", sa.UUID(), nullable=False),
        sa.Column("credential_type", sa.String(length=32), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("previous_version", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("grace_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "credential_type IN ('rabbitmq', 'mqtt', 'app_service_token')",
            name="ck_credential_rotation_type",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'grace', 'rolled_back', 'retired')",
            name="ck_credential_rotation_status",
        ),
        sa.CheckConstraint(
            "current_version >= 1",
            name="ck_credential_rotation_current_version",
        ),
        sa.CheckConstraint(
            "previous_version IS NULL OR previous_version >= 1",
            name="ck_credential_rotation_previous_version",
        ),
        sa.ForeignKeyConstraint(
            ["app_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_credential_rotation_states_app_id",
        "credential_rotation_states",
        ["app_id"],
    )
    op.create_index(
        "ix_credential_rotation_app_type_status",
        "credential_rotation_states",
        ["app_id", "credential_type", "status"],
    )
    op.create_index(
        "uq_credential_rotation_non_terminal",
        "credential_rotation_states",
        ["app_id", "credential_type"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('active', 'grace', 'rolled_back')"
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("credential_rotation_states"):
        return
    op.drop_index(
        "uq_credential_rotation_non_terminal",
        table_name="credential_rotation_states",
    )
    op.drop_index(
        "ix_credential_rotation_app_type_status",
        table_name="credential_rotation_states",
    )
    op.drop_index(
        "ix_credential_rotation_states_app_id",
        table_name="credential_rotation_states",
    )
    op.drop_table("credential_rotation_states")
