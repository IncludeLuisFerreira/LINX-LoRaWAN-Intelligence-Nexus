"""Testes da migration de metering (#457) em Postgres real."""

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
PARENT_REVISION = "d0e1f2a3b4c5"
TARGET_REVISION = "e1f2a3b4c5d6"
NEW_TABLES = {"usage_daily", "usage_event"}


@pytest.fixture
def migration_db(monkeypatch):
    import logging.config

    from linx_shared.core.config import settings as shared_settings

    # env.py chama fileConfig(); não desligar loggers do pytest/caplog.
    monkeypatch.setattr(logging.config, "fileConfig", lambda *a, **k: None)
    schema = f"migration_457_usage_{uuid.uuid4().hex[:8]}"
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


def _control_revision(migration_db) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT version_num FROM alembic_version_control_api")
        ).scalar_one()


def test_control_api_alembic_has_single_head():
    config = Config(str(CONTROL_INI))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1


def test_upgrade_creates_tables_and_downgrade_drops(migration_db):
    command.upgrade(migration_db.identity_config, "head")
    # Alvo fixo da #457: o head do control_api avança em issues seguintes
    # (ex.: 0011/#459), por isso esta migration é validada no seu revision.
    command.upgrade(migration_db.control_config, TARGET_REVISION)

    assert _control_revision(migration_db) == TARGET_REVISION
    assert NEW_TABLES <= _table_names(migration_db)
    with migration_db.engine.connect() as connection:
        pk_columns = list(
            connection.execute(
                sa.text(
                    "SELECT column_name FROM information_schema.key_column_"
                    "usage k JOIN information_schema.table_constraints c "
                    "ON k.constraint_name = c.constraint_name "
                    "AND k.table_schema = c.table_schema "
                    "AND k.table_name = c.table_name "
                    "WHERE k.table_schema = :schema "
                    "AND k.table_name = 'usage_daily' "
                    "AND c.constraint_type = 'PRIMARY KEY' "
                    "ORDER BY k.ordinal_position"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )
    assert pk_columns == ["tenant_id", "app_id", "metric", "day"]

    command.downgrade(migration_db.control_config, PARENT_REVISION)

    assert _control_revision(migration_db) == PARENT_REVISION
    tables = _table_names(migration_db)
    assert not (NEW_TABLES & tables)
    assert "tenant" in tables
