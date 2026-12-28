"""scope device dev_eui uniqueness by application (#445)

Revision ID: b445c1d2e3f4
Revises: a444b8c9d0e1
Create Date: 2026-12-27 15:00:00.000000

Substitui a unicidade global de ``devices.dev_eui`` por
``UniqueConstraint(app_id, dev_eui)``. A migration roda em transação única:
remove o índice antigo, normaliza ``dev_eui`` para minúsculas em ``devices``
e em todas as tabelas do schema com coluna textual ``dev_eui``
(``alert``/``downlink_queue``/``telemetry`` quando existirem), remapeia FKs
filhas (``telemetry_field.device_id``) e remove duplicatas por
``(app_id, dev_eui)``. Assim referências antigas com caixa alta continuam
casando com o ``dev_eui`` canônico do device.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b445c1d2e3f4"
down_revision: Union[str, Sequence[str], None] = "a444b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _remap_and_delete_duplicate(bind, duplicate_id, keeper_id) -> None:
    """Move filhos de ``duplicate_id`` para ``keeper_id`` antes de apagar."""
    params = {"duplicate": duplicate_id, "keeper": keeper_id}
    bind.execute(
        sa.text(
            "UPDATE telemetry_field tf SET device_id = :keeper "
            "WHERE tf.device_id = :duplicate "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM telemetry_field k "
            "  WHERE k.device_id = :keeper "
            "  AND k.field_name = tf.field_name"
            ")"
        ),
        params,
    )
    # Filhos cujo field_name já existe no keeper são duplicatas do próprio
    # perfil semântico; remove apenas o conflito antes de remover o device.
    bind.execute(
        sa.text("DELETE FROM telemetry_field WHERE device_id = :duplicate"),
        params,
    )
    bind.execute(
        sa.text("DELETE FROM devices WHERE id = :duplicate"),
        params,
    )


def _lowercase_dev_eui_references(bind) -> None:
    """Normaliza colunas textuais ``dev_eui`` no mesmo schema/transação."""
    tables = (
        bind.execute(
            sa.text(
                "SELECT c.table_name FROM information_schema.columns c "
                "JOIN information_schema.tables t "
                "ON t.table_schema = c.table_schema "
                "AND t.table_name = c.table_name "
                "WHERE c.table_schema = current_schema() "
                "AND c.column_name = 'dev_eui' "
                "AND c.table_name <> 'devices' "
                "AND t.table_type = 'BASE TABLE' "
                "ORDER BY c.table_name"
            )
        )
        .scalars()
        .all()
    )
    preparer = bind.dialect.identifier_preparer
    for table in tables:
        quoted_table = preparer.quote(table)
        bind.execute(
            sa.text(
                f"UPDATE {quoted_table} SET dev_eui = lower(dev_eui) "
                "WHERE dev_eui <> lower(dev_eui)"
            )
        )


def _deduplicate_devices(bind) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT id, app_id, dev_eui FROM devices "
            "ORDER BY app_id, dev_eui, created_at, id"
        )
    ).all()
    keepers: dict[tuple[object, str], object] = {}
    for row in rows:
        key = (row.app_id, row.dev_eui)
        keeper_id = keepers.get(key)
        if keeper_id is None:
            keepers[key] = row.id
            continue
        _remap_and_delete_duplicate(bind, row.id, keeper_id)


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()

    op.drop_index("ix_devices_dev_eui", table_name="devices")
    bind.execute(
        sa.text(
            "UPDATE devices SET dev_eui = lower(dev_eui) "
            "WHERE dev_eui <> lower(dev_eui)"
        )
    )
    _lowercase_dev_eui_references(bind)
    _deduplicate_devices(bind)

    op.create_unique_constraint(
        "uq_devices_app_id_dev_eui",
        "devices",
        ["app_id", "dev_eui"],
    )
    op.create_index(
        "ix_devices_dev_eui",
        "devices",
        ["dev_eui"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    bind = op.get_bind()
    duplicate = bind.execute(
        sa.text(
            "SELECT dev_eui FROM devices "
            "GROUP BY dev_eui HAVING count(*) > 1 LIMIT 1"
        )
    ).scalar()
    if duplicate is not None:
        raise RuntimeError(
            "cannot downgrade #445: dev_eui is shared across applications "
            f"({duplicate}); resolve collisions before downgrading"
        )

    op.drop_constraint(
        "uq_devices_app_id_dev_eui",
        "devices",
        type_="unique",
    )
    op.drop_index("ix_devices_dev_eui", table_name="devices")
    op.create_index(
        "ix_devices_dev_eui",
        "devices",
        ["dev_eui"],
        unique=True,
    )
