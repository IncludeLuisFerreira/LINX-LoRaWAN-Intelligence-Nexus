"""Testes da migration 0011 (inventário de gateways, #459) em Postgres real."""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

IDENTITY_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
CONTROL_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
R0009 = "d0e1f2a3b4c5"
R0010_ONBOARDING = "e458f0a1b2c3"
R0010_USAGE = "e1f2a3b4c5d6"
R0011_GATEWAYS = "f2a3b4c5d6e7"


@pytest.fixture
def migration_db(monkeypatch):
    import logging.config

    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(logging.config, "fileConfig", lambda *a, **k: None)
    schema = f"migration_459_gw_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(shared_settings.database_url)
    with admin.begin() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))

    separator = "&" if "?" in shared_settings.database_url else "?"
    schema_url = (
        f"{shared_settings.database_url}{separator}"
        f"options=-csearch_path={schema}"
    )
    monkeypatch.setattr(shared_settings, "database_url", schema_url)

    engine = sa.create_engine(schema_url)
    try:
        yield SimpleNamespace(
            identity_config=Config(str(IDENTITY_INI)),
            control_config=Config(str(CONTROL_INI)),
            engine=engine,
            schema=schema,
        )
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _control_revision(migration_db) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT version_num FROM alembic_version_control_api")
        ).scalar_one()


def _table_names(migration_db) -> set[str]:
    with migration_db.engine.connect() as connection:
        return set(
            connection.execute(
                sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :schema"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )


def test_0011_is_single_head_with_expected_chain():
    config = Config(str(CONTROL_INI))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == [R0011_GATEWAYS]
    revision = script.get_revision(R0011_GATEWAYS)
    assert revision is not None
    assert revision.down_revision == R0010_USAGE
    assert script.get_revision(R0010_USAGE).down_revision == (R0010_ONBOARDING)
    assert script.get_revision(R0010_ONBOARDING).down_revision == R0009


def test_chain_upgrade_and_downgrade_gateway_inventory(migration_db):
    command.upgrade(migration_db.identity_config, "head")

    command.upgrade(migration_db.control_config, R0009)
    assert _control_revision(migration_db) == R0009
    command.upgrade(migration_db.control_config, R0010_ONBOARDING)
    assert _control_revision(migration_db) == R0010_ONBOARDING
    command.upgrade(migration_db.control_config, R0010_USAGE)
    assert _control_revision(migration_db) == R0010_USAGE
    assert "gateway_inventory" not in _table_names(migration_db)

    command.upgrade(migration_db.control_config, "head")
    assert _control_revision(migration_db) == R0011_GATEWAYS
    assert "gateway_inventory" in _table_names(migration_db)

    with migration_db.engine.connect() as connection:
        fk_count = connection.execute(
            sa.text(
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE table_schema = :schema "
                "AND table_name = 'gateway_inventory' "
                "AND constraint_type = 'FOREIGN KEY'"
            ),
            {"schema": migration_db.schema},
        ).scalar_one()
        pk_columns = list(
            connection.execute(
                sa.text(
                    "SELECT column_name FROM information_schema.key_column_"
                    "usage k JOIN information_schema.table_constraints c "
                    "ON k.constraint_name = c.constraint_name "
                    "AND k.table_schema = c.table_schema "
                    "AND k.table_name = c.table_name "
                    "WHERE k.table_schema = :schema "
                    "AND k.table_name = 'gateway_inventory' "
                    "AND c.constraint_type = 'PRIMARY KEY' "
                    "ORDER BY k.ordinal_position"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )
    assert fk_count == 0
    assert pk_columns == ["gateway_id"]

    command.downgrade(migration_db.control_config, R0010_USAGE)
    assert _control_revision(migration_db) == R0010_USAGE
    assert "gateway_inventory" not in _table_names(migration_db)


def test_0011_enforces_gateway_id_format_check(migration_db):
    command.upgrade(migration_db.identity_config, "head")
    command.upgrade(migration_db.control_config, "head")

    with migration_db.engine.connect() as connection:
        check_defs = list(
            connection.execute(
                sa.text(
                    "SELECT pg_get_constraintdef(c.oid) "
                    "FROM pg_constraint c "
                    "JOIN pg_class t ON t.oid = c.conrelid "
                    "JOIN pg_namespace n ON n.oid = t.relnamespace "
                    "WHERE n.nspname = :schema "
                    "AND t.relname = 'gateway_inventory' "
                    "AND c.contype = 'c'"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )
    assert any(
        "gateway_id" in definition and "0-9a-f" in definition
        for definition in check_defs
    )

    with pytest.raises(sa.exc.IntegrityError):
        with migration_db.engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO gateway_inventory "
                    "(gateway_id, name) VALUES (:gateway_id, :name)"
                ),
                {"gateway_id": "INVALID", "name": "bad"},
            )
