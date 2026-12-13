"""add device network connection

Revision ID: 0fa107dc14e4
Revises: 0de6ee6478ef
Create Date: 2026-12-12 00:00:03.000000

Adiciona o vínculo ``devices.network_connection_id`` (FK SET NULL) e
``external_provider_device_id`` (unique por conexão) e liga os devices
existentes à conexão ``chirpstack`` default do app.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0fa107dc14e4"
down_revision: Union[str, Sequence[str], None] = "0de6ee6478ef"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _backfill_device_connections() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE devices d SET network_connection_id = ("
            "  SELECT nc.id FROM network_connections nc "
            "  WHERE nc.app_id = d.app_id AND nc.is_default = true "
            "  ORDER BY nc.created_at, nc.id LIMIT 1"
            ") "
            "WHERE d.network_connection_id IS NULL "
            "AND EXISTS ("
            "  SELECT 1 FROM network_connections nc "
            "  WHERE nc.app_id = d.app_id AND nc.is_default = true"
            ")"
        )
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "devices",
        sa.Column("network_connection_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "devices",
        sa.Column(
            "external_provider_device_id",
            sa.String(length=128),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        "fk_devices_network_connection_id",
        "devices",
        "network_connections",
        ["network_connection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_devices_network_connection_external_id",
        "devices",
        ["network_connection_id", "external_provider_device_id"],
    )

    _backfill_device_connections()


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        "uq_devices_network_connection_external_id",
        "devices",
        type_="unique",
    )
    op.drop_constraint(
        "fk_devices_network_connection_id",
        "devices",
        type_="foreignkey",
    )
    op.drop_column("devices", "external_provider_device_id")
    op.drop_column("devices", "network_connection_id")
