"""Testes da migration tenant_quota (#444) em Postgres real."""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PARENT_REVISION = "d3e4f5a6b7c8"
NEW_TABLE = "tenant_quota"


@pytest.fixture
def migration_db(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_444_{uuid.uuid4().hex[:8]}"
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
    config = Config(str(ALEMBIC_INI))
    try:
        yield SimpleNamespace(config=config, engine=engine, schema=schema)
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


def _current_revision(migration_db) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def _create_tenant(migration_db) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO tenant (id, created_at, updated_at, name, "
                "description, can_have_gateways, max_gateway_count, "
                "max_device_count, private_gateways_up, "
                "private_gateways_down, tags) VALUES "
                "(:id, now(), now(), 'tenant-quota', '', false, 0, 0, "
                "false, false, '{}'::jsonb)"
            ),
            {"id": tenant_id},
        )
    return tenant_id


def test_alembic_has_single_head():
    config = Config(str(ALEMBIC_INI))
    heads = ScriptDirectory.from_config(config).get_heads()
    assert len(heads) == 1


def test_upgrade_creates_table_without_seed_rows(migration_db):
    command.upgrade(migration_db.config, "head")

    expected_head = ScriptDirectory.from_config(
        migration_db.config
    ).get_current_head()
    assert _current_revision(migration_db) == expected_head
    assert NEW_TABLE in _table_names(migration_db)
    with migration_db.engine.connect() as connection:
        count = connection.execute(
            sa.text("SELECT count(*) FROM tenant_quota")
        ).scalar_one()
        columns = {
            row.column_name: row.data_type
            for row in connection.execute(
                sa.text(
                    "SELECT column_name, data_type "
                    "FROM information_schema.columns "
                    "WHERE table_schema = :schema "
                    "AND table_name = 'tenant_quota'"
                ),
                {"schema": migration_db.schema},
            )
        }
    assert count == 0
    assert columns == {
        "tenant_id": "uuid",
        "resource": "character varying",
        "limit": "bigint",
        "updated_at": "timestamp with time zone",
    }


def test_default_limit_zero_and_constraints(migration_db):
    command.upgrade(migration_db.config, "head")
    tenant_id = _create_tenant(migration_db)
    with migration_db.engine.begin() as connection:
        limit = connection.execute(
            sa.text(
                "INSERT INTO tenant_quota (tenant_id, resource) "
                "VALUES (:tenant_id, 'applications') RETURNING \"limit\""
            ),
            {"tenant_id": tenant_id},
        ).scalar_one()
    assert limit == 0

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO tenant_quota (tenant_id, resource) "
                    "VALUES (:tenant_id, 'applications')"
                ),
                {"tenant_id": tenant_id},
            )

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            connection.execute(
                sa.text(
                    'INSERT INTO tenant_quota (tenant_id, resource, "limit") '
                    "VALUES (:tenant_id, 'devices', -1)"
                ),
                {"tenant_id": tenant_id},
            )


def test_downgrade_drops_table(migration_db):
    command.upgrade(migration_db.config, "head")
    assert NEW_TABLE in _table_names(migration_db)

    command.downgrade(migration_db.config, PARENT_REVISION)
    assert _current_revision(migration_db) == PARENT_REVISION
    assert NEW_TABLE not in _table_names(migration_db)
