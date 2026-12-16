"""backfill deterministic telemetry_edge_url for existing instances

Revision ID: d3e4f5a6b7c8
Revises: c2d3e4f5a6b7
Create Date: 2026-12-14 00:00:03.000000
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3e4f5a6b7c8"
down_revision: Union[str, Sequence[str], None] = "c2d3e4f5a6b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Preenche a URL determinística do edge do tenant em linhas antigas."""
    # chr(58) evita que o parser de bind params do SQLAlchemy interprete
    # ':8000' como parâmetro nomeado dentro do literal SQL.
    op.execute(
        "UPDATE application_instances "
        "SET telemetry_edge_url = "
        "('http://telemetry-edge-' || app_id::text || chr(58) || '8000') "
        "WHERE telemetry_edge_url IS NULL "
        "OR btrim(telemetry_edge_url) = ''"
    )


def downgrade() -> None:
    """Mantém as URLs preenchidas; não há estado anterior recuperável."""
    pass
