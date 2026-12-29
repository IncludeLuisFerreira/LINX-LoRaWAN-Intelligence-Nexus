"""create gateway_inventory table (#459)

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-28

Inventário operacional local de gateways compartilhados. Sem FK para o banco
do ChirpStack; a frequência/região/capacidade são metadados locais e o status
é derivado do ``last_seen_at`` lido do ChirpStack em tempo de requisição.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("gateway_inventory"):
        return
    op.create_table(
        "gateway_inventory",
        sa.Column("gateway_id", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column(
            "description",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "location",
            sa.String(length=255),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "region",
            sa.String(length=32),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "frequency",
            sa.String(length=32),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "max_clients",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "max_devices",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "gateway_id ~ '^[0-9a-f]{16}$'",
            name="ck_gateway_inventory_gateway_id_format",
        ),
        sa.CheckConstraint(
            "max_clients >= 0",
            name="ck_gateway_inventory_max_clients_non_negative",
        ),
        sa.CheckConstraint(
            "max_devices >= 0",
            name="ck_gateway_inventory_max_devices_non_negative",
        ),
        sa.PrimaryKeyConstraint("gateway_id"),
    )
    op.create_index(
        "ix_gateway_inventory_region",
        "gateway_inventory",
        ["region"],
    )
    op.create_index(
        "ix_gateway_inventory_frequency",
        "gateway_inventory",
        ["frequency"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("gateway_inventory"):
        return
    op.drop_index(
        "ix_gateway_inventory_frequency",
        table_name="gateway_inventory",
    )
    op.drop_index(
        "ix_gateway_inventory_region",
        table_name="gateway_inventory",
    )
    op.drop_table("gateway_inventory")
