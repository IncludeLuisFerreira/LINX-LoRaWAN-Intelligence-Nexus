"""add network connections

Revision ID: 0de6ee6478ef
Revises: c5f70612f359
Create Date: 2026-12-12 00:00:02.000000

Cria ``network_connections`` (conexão southbound por aplicação) e faz o
backfill idempotente de uma conexão ``chirpstack`` default para cada
aplicação existente. O ``config_encrypted`` fica NULL no backfill: a conexão
ChirpStack interna usa as settings do serviço, sem configuração por app.
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0de6ee6478ef"
down_revision: Union[str, Sequence[str], None] = "c5f70612f359"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _backfill_default_connections() -> None:
    bind = op.get_bind()
    applications = bind.execute(
        sa.text(
            "SELECT a.id AS app_id, a.tenant_id FROM application a "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM network_connections nc "
            "  WHERE nc.app_id = a.id AND nc.is_default = true"
            ")"
        )
    ).all()
    for application in applications:
        # O token do backfill não é exibido; gira-se um novo na API.
        token_hash = uuid.uuid4().bytes + uuid.uuid4().bytes
        bind.execute(
            sa.text(
                "INSERT INTO network_connections "
                "(id, tenant_id, app_id, name, provider_type, "
                "config_encrypted, ingest_token_hash, is_default, status, "
                "created_at) VALUES "
                "(:id, :tenant_id, :app_id, 'ChirpStack', 'chirpstack', "
                "NULL, :token_hash, true, 'active', now()) "
                "ON CONFLICT DO NOTHING"
            ),
            {
                "id": uuid.uuid4(),
                "tenant_id": application.tenant_id,
                "app_id": application.app_id,
                "token_hash": token_hash,
            },
        )


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "network_connections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("app_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("provider_type", sa.String(length=32), nullable=False),
        sa.Column("config_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("ingest_token_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "is_default",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "provider_type IN "
            "('chirpstack','ttn','everynet','generic_ingest')",
            name="ck_network_connections_provider_type",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["app_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "app_id", "name", name="uq_network_connections_app_name"
        ),
        sa.UniqueConstraint(
            "ingest_token_hash",
            name="uq_network_connections_ingest_token_hash",
        ),
    )
    op.create_index(
        "ix_network_connections_app_id",
        "network_connections",
        ["app_id"],
        unique=False,
    )

    _backfill_default_connections()


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_network_connections_app_id",
        table_name="network_connections",
    )
    op.drop_table("network_connections")
