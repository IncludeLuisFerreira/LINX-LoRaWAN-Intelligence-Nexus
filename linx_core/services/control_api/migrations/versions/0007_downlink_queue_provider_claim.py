"""add provider snapshot and claim token to downlink_queue (#96/#97)

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-22

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "f6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Congela o provedor da fila e adiciona token de posse do claim."""
    op.add_column(
        "downlink_queue",
        sa.Column(
            "provider_type",
            sa.String(length=32),
            nullable=False,
            server_default="chirpstack",
        ),
    )
    op.add_column(
        "downlink_queue",
        sa.Column("claim_token", sa.UUID(), nullable=True),
    )
    op.execute("""
        UPDATE downlink_queue AS q
        SET provider_type = COALESCE(
            (
                SELECT nc.provider_type
                FROM network_connections AS nc
                WHERE nc.id = q.network_connection_id
            ),
            'chirpstack'
        )
        """)


def downgrade() -> None:
    """Remove snapshot de provedor e token de claim."""
    op.drop_column("downlink_queue", "claim_token")
    op.drop_column("downlink_queue", "provider_type")
