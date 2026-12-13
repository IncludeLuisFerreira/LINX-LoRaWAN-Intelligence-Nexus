"""add webhook tables

Revision ID: c5f70612f359
Revises: ffd4266acea2
Create Date: 2026-12-12 00:00:01.000000

Cria ``webhook_endpoints`` (configuração por aplicação) e
``webhook_deliveries`` (log/idempotência das tentativas de entrega). As colunas
espelham os modelos de ``linx_shared.models`` e ganham ``server_default`` para
que escritores fora do ORM também recebam os defaults definidos na spec §4.4.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c5f70612f359"
down_revision: Union[str, Sequence[str], None] = "ffd4266acea2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("credential_id", sa.UUID(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column(
            "events",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"up\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["api_credentials.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_webhook_endpoints_application_id",
        "webhook_endpoints",
        ["application_id"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_endpoints_application_enabled",
        "webhook_endpoints",
        ["application_id", "enabled"],
        unique=False,
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("webhook_id", sa.UUID(), nullable=False),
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
            "next_attempt_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','success','failed','dead')",
            name="ck_webhook_deliveries_status",
        ),
        sa.ForeignKeyConstraint(
            ["webhook_id"],
            ["webhook_endpoints.id"],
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
        "ix_webhook_deliveries_created_at",
        "webhook_deliveries",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_deliveries_webhook_created",
        "webhook_deliveries",
        ["webhook_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_webhook_deliveries_application_created",
        "webhook_deliveries",
        ["application_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_webhook_deliveries_retry_pending",
        "webhook_deliveries",
        ["next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending','failed')"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_webhook_deliveries_retry_pending",
        table_name="webhook_deliveries",
        postgresql_where=sa.text("status IN ('pending','failed')"),
    )
    op.drop_index(
        "ix_webhook_deliveries_application_created",
        table_name="webhook_deliveries",
    )
    op.drop_index(
        "ix_webhook_deliveries_webhook_created",
        table_name="webhook_deliveries",
    )
    op.drop_index(
        "ix_webhook_deliveries_created_at",
        table_name="webhook_deliveries",
    )
    op.drop_table("webhook_deliveries")
    op.drop_index(
        "ix_webhook_endpoints_application_enabled",
        table_name="webhook_endpoints",
    )
    op.drop_index(
        "ix_webhook_endpoints_application_id",
        table_name="webhook_endpoints",
    )
    op.drop_table("webhook_endpoints")
