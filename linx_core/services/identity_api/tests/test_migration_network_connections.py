"""Testes das migrations de conexões southbound (#376).

A cadeia completa roda em um schema Postgres descartável. O backfill da
conexão ``chirpstack`` default e do vínculo dos devices existentes é
exercitado com dados inseridos entre a revisão pai e ``head``.
"""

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
PARENT_REVISION = "c5f70612f359"
REV3 = "0de6ee6478ef"
DEVICE_COLUMNS = {
    "network_connection_id",
    "external_provider_device_id",
}


@pytest.fixture
def migration_db(monkeypatch):
    """Cria um schema vazio e aponta o Alembic para ele."""
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_376_{uuid.uuid4().hex[:8]}"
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


def _columns(migration_db, table: str) -> dict[str, dict]:
    with migration_db.engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT column_name, data_type, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = :table"
            ),
            {"schema": migration_db.schema, "table": table},
        ).all()
    return {
        row.column_name: {
            "data_type": row.data_type,
            "nullable": row.is_nullable == "YES",
        }
        for row in rows
    }


def _create_application(migration_db, name: str = "app-migration-test"):
    tenant_id = uuid.uuid4()
    application_id = uuid.uuid4()
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO tenant (id, created_at, updated_at, name, "
                "description, can_have_gateways, max_gateway_count, "
                "max_device_count, private_gateways_up, "
                "private_gateways_down, tags) VALUES "
                "(:id, now(), now(), :name, '', false, 0, 0, false, false, "
                "'{}'::jsonb)"
            ),
            {"id": tenant_id, "name": f"tenant-{name}"},
        )
        connection.execute(
            sa.text(
                "INSERT INTO application (id, tenant_id, created_at, "
                "updated_at, name, description, tags) VALUES "
                "(:id, :tenant_id, now(), now(), :name, '', '{}'::jsonb)"
            ),
            {
                "id": application_id,
                "tenant_id": tenant_id,
                "name": name,
            },
        )
    return tenant_id, application_id


def _insert_connection(
    connection,
    tenant_id: uuid.UUID,
    application_id: uuid.UUID,
    *,
    name: str,
    provider_type: str = "ttn",
    token_hash: bytes | None = None,
    default: bool = False,
):
    return connection.execute(
        sa.text(
            "INSERT INTO network_connections "
            "(id, tenant_id, app_id, name, provider_type, "
            "config_encrypted, ingest_token_hash, is_default, status) "
            "VALUES (:id, :tenant_id, :app_id, :name, :provider_type, "
            "NULL, :token_hash, :is_default, 'active')"
        ),
        {
            "id": uuid.uuid4(),
            "tenant_id": tenant_id,
            "app_id": application_id,
            "name": name,
            "provider_type": provider_type,
            "token_hash": token_hash or uuid.uuid4().bytes * 2,
            "is_default": default,
        },
    )


def test_upgrade_creates_table(migration_db):
    command.upgrade(migration_db.config, "head")

    expected_head = ScriptDirectory.from_config(
        migration_db.config
    ).get_current_head()
    assert _current_revision(migration_db) == expected_head
    assert "network_connections" in _table_names(migration_db)
    columns = _columns(migration_db, "network_connections")
    assert {
        "id",
        "tenant_id",
        "app_id",
        "name",
        "provider_type",
        "config_encrypted",
        "ingest_token_hash",
        "is_default",
        "status",
        "created_at",
    } <= set(columns)
    assert columns["ingest_token_hash"]["data_type"] == "bytea"
    assert columns["config_encrypted"]["data_type"] == "bytea"


def test_downgrade_drops_table(migration_db):
    command.upgrade(migration_db.config, "head")

    command.downgrade(migration_db.config, PARENT_REVISION)

    assert "network_connections" not in _table_names(migration_db)
    assert DEVICE_COLUMNS.isdisjoint(_columns(migration_db, "devices"))


def test_provider_type_check(migration_db):
    command.upgrade(migration_db.config, "head")
    tenant_id, application_id = _create_application(migration_db)

    with migration_db.engine.begin() as connection:
        _insert_connection(
            connection,
            tenant_id,
            application_id,
            name="TTN válida",
            provider_type="ttn",
        )

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            _insert_connection(
                connection,
                tenant_id,
                application_id,
                name="Inválido",
                provider_type="bogus",
            )


def test_unique_constraints(migration_db):
    command.upgrade(migration_db.config, "head")
    tenant_id, application_id = _create_application(migration_db)

    with migration_db.engine.begin() as connection:
        _insert_connection(
            connection, tenant_id, application_id, name="Duplicada"
        )

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            _insert_connection(
                connection, tenant_id, application_id, name="Duplicada"
            )

    shared_hash = uuid.uuid4().bytes * 2
    with migration_db.engine.begin() as connection:
        _insert_connection(
            connection,
            tenant_id,
            application_id,
            name="Hash A",
            token_hash=shared_hash,
        )

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            _insert_connection(
                connection,
                tenant_id,
                application_id,
                name="Hash B",
                token_hash=shared_hash,
            )


def test_backfill_creates_default_connection_per_app(migration_db):
    command.upgrade(migration_db.config, PARENT_REVISION)
    _, app_one = _create_application(migration_db, "App Um")
    _, app_two = _create_application(migration_db, "App Dois")

    command.upgrade(migration_db.config, "head")

    with migration_db.engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT app_id, provider_type, is_default, "
                "length(ingest_token_hash) AS hash_len "
                "FROM network_connections ORDER BY app_id"
            )
        ).all()

    by_app = {row.app_id: row for row in rows}
    assert set(by_app) == {app_one, app_two}
    for row in rows:
        assert row.provider_type == "chirpstack"
        assert row.is_default is True
        assert row.hash_len == 32


def test_upgrade_adds_device_columns(migration_db):
    command.upgrade(migration_db.config, "head")

    columns = _columns(migration_db, "devices")
    assert DEVICE_COLUMNS <= set(columns)
    assert columns["network_connection_id"]["nullable"] is True
    assert columns["external_provider_device_id"]["nullable"] is True
    assert columns["external_provider_device_id"]["data_type"] == (
        "character varying"
    )


def test_downgrade_removes_device_columns(migration_db):
    command.upgrade(migration_db.config, "head")

    command.downgrade(migration_db.config, REV3)

    assert DEVICE_COLUMNS.isdisjoint(_columns(migration_db, "devices"))


def test_backfill_links_devices_to_default_connection(migration_db):
    command.upgrade(migration_db.config, PARENT_REVISION)
    _, application_id = _create_application(migration_db)
    device_id = uuid.uuid4()
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO devices (id, dev_eui, app_id, join_eui, "
                "app_key, created_at, updated_at, device_profile_id) VALUES "
                "(:id, '1122334455667788', :app_id, '0102030405060708', "
                ":app_key, now(), now(), :device_profile_id)"
            ),
            {
                "id": device_id,
                "app_id": application_id,
                "app_key": b"encrypted",
                "device_profile_id": uuid.uuid4(),
            },
        )

    command.upgrade(migration_db.config, "head")

    with migration_db.engine.connect() as connection:
        device_connection = connection.execute(
            sa.text(
                "SELECT network_connection_id FROM devices WHERE id = :id"
            ),
            {"id": device_id},
        ).scalar_one()
        default_connection = connection.execute(
            sa.text(
                "SELECT id FROM network_connections "
                "WHERE app_id = :app_id AND is_default = true"
            ),
            {"app_id": application_id},
        ).scalar_one()

    assert device_connection == default_connection
    assert (
        _columns(migration_db, "devices")["network_connection_id"]["nullable"]
        is True
    )
