"""Testes da migration #445: unicidade de dev_eui por aplicação."""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PARENT_REVISION = "a444b8c9d0e1"
TARGET_REVISION = "b445c1d2e3f4"


@pytest.fixture
def migration_db(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_445_{uuid.uuid4().hex[:8]}"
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


def _create_application(migration_db, name: str):
    tenant_id = uuid.uuid4()
    app_id = uuid.uuid4()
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
            {"id": app_id, "tenant_id": tenant_id, "name": name},
        )
    return app_id


def _insert_device(
    connection,
    *,
    app_id,
    dev_eui,
    created_at: str = "now()",
    with_fields: tuple[str, ...] = (),
):
    device_id = uuid.uuid4()
    connection.execute(
        sa.text(
            "INSERT INTO devices (id, dev_eui, app_id, join_eui, app_key, "
            "created_at, updated_at, device_profile_id) VALUES "
            "(:id, :dev_eui, :app_id, '0011223344556677', :app_key, "
            f"{created_at}, now(), :profile_id)"
        ),
        {
            "id": device_id,
            "dev_eui": dev_eui,
            "app_id": app_id,
            "app_key": b"encrypted",
            "profile_id": uuid.uuid4(),
        },
    )
    for field_name in with_fields:
        connection.execute(
            sa.text(
                "INSERT INTO telemetry_field (id, device_id, field_name, "
                "chart_type, aggregation, sort_order) VALUES "
                "(:id, :device_id, :field_name, 'line', 'none', 0)"
            ),
            {
                "id": uuid.uuid4(),
                "device_id": device_id,
                "field_name": field_name,
            },
        )
    return device_id


def test_upgrade_dedups_remaps_fk_and_backfills_lowercase(migration_db):
    command.upgrade(migration_db.config, PARENT_REVISION)
    app_one = _create_application(migration_db, "App Um")
    app_two = _create_application(migration_db, "App Dois")
    with migration_db.engine.begin() as connection:
        keeper = _insert_device(
            connection,
            app_id=app_one,
            dev_eui="aabbccddeeff0011",
            created_at="now() - interval '2 minutes'",
            with_fields=("temperature",),
        )
        duplicate = _insert_device(
            connection,
            app_id=app_one,
            dev_eui="AABBCCDDEEFF0011",
            created_at="now() - interval '1 minute'",
        )
        # Filho conflitante + filho só do duplicado para provar remapeamento.
        connection.execute(
            sa.text(
                "INSERT INTO telemetry_field (id, device_id, field_name, "
                "chart_type, aggregation, sort_order) VALUES "
                "(:id, :device_id, 'temperature', 'line', 'none', 0), "
                "(:id2, :device_id, 'battery', 'gauge', 'avg', 1)"
            ),
            {"id": uuid.uuid4(), "id2": uuid.uuid4(), "device_id": duplicate},
        )
        other = _insert_device(
            connection,
            app_id=app_two,
            dev_eui="CCDDEEFF00112233",
        )

    command.upgrade(migration_db.config, TARGET_REVISION)

    with migration_db.engine.connect() as connection:
        current = connection.execute(
            sa.text("SELECT version_num FROM alembic_version")
        ).scalar_one()
    assert current == TARGET_REVISION
    with migration_db.engine.connect() as connection:
        devices = connection.execute(
            sa.text(
                "SELECT id, app_id, dev_eui FROM devices ORDER BY app_id, id"
            )
        ).all()
        assert {row.id for row in devices} == {keeper, other}
        assert {row.dev_eui for row in devices} == {
            "aabbccddeeff0011",
            "ccddeeff00112233",
        }
        fields = connection.execute(
            sa.text(
                "SELECT device_id, field_name FROM telemetry_field "
                "ORDER BY field_name"
            )
        ).all()
        assert [(row.device_id, row.field_name) for row in fields] == [
            (keeper, "battery"),
            (keeper, "temperature"),
        ]
        orphan_count = connection.execute(
            sa.text(
                "SELECT count(*) FROM telemetry_field tf "
                "LEFT JOIN devices d ON d.id = tf.device_id "
                "WHERE d.id IS NULL"
            )
        ).scalar_one()
        assert orphan_count == 0


def test_upgrade_normalizes_textual_dev_eui_references(migration_db):
    command.upgrade(migration_db.config, PARENT_REVISION)
    app_one = _create_application(migration_db, "App Um")
    with migration_db.engine.begin() as connection:
        _insert_device(
            connection,
            app_id=app_one,
            dev_eui="aabbccddeeff0011",
        )
        for table in ("alert", "downlink_queue", "telemetry"):
            connection.execute(
                sa.text(
                    f"CREATE TABLE {table} "
                    "(id uuid PRIMARY KEY, dev_eui varchar(16) NOT NULL)"
                )
            )
            connection.execute(
                sa.text(
                    f"INSERT INTO {table} (id, dev_eui) "
                    "VALUES (:id, 'AABBCCDDEEFF0011')"
                ),
                {"id": uuid.uuid4()},
            )

    command.upgrade(migration_db.config, "head")

    with migration_db.engine.connect() as connection:
        for table in ("alert", "downlink_queue", "telemetry"):
            count = connection.execute(
                sa.text(
                    f"SELECT count(*) FROM {table} r "
                    "JOIN devices d ON d.dev_eui = r.dev_eui "
                    "WHERE r.dev_eui = 'aabbccddeeff0011'"
                )
            ).scalar_one()
            assert count == 1


def test_upgraded_constraint_allows_cross_app_and_blocks_same_app(
    migration_db,
):
    command.upgrade(migration_db.config, "head")
    app_one = _create_application(migration_db, "App Um")
    app_two = _create_application(migration_db, "App Dois")
    dev_eui = "1122334455667788"
    with migration_db.engine.begin() as connection:
        _insert_device(connection, app_id=app_one, dev_eui=dev_eui)
        _insert_device(connection, app_id=app_two, dev_eui=dev_eui)

    with pytest.raises(sa.exc.IntegrityError):
        with migration_db.engine.begin() as connection:
            _insert_device(connection, app_id=app_one, dev_eui=dev_eui)


def test_downgrade_fails_explicitly_on_cross_app_collision(migration_db):
    command.upgrade(migration_db.config, "head")
    app_one = _create_application(migration_db, "App Um")
    app_two = _create_application(migration_db, "App Dois")
    dev_eui = "1122334455667788"
    with migration_db.engine.begin() as connection:
        _insert_device(connection, app_id=app_one, dev_eui=dev_eui)
        _insert_device(connection, app_id=app_two, dev_eui=dev_eui)

    with pytest.raises(RuntimeError, match="cannot downgrade #445"):
        command.downgrade(migration_db.config, PARENT_REVISION)


def test_downgrade_restores_global_unique_without_collision(migration_db):
    command.upgrade(migration_db.config, "head")
    app_one = _create_application(migration_db, "App Um")
    with migration_db.engine.begin() as connection:
        _insert_device(
            connection,
            app_id=app_one,
            dev_eui="1122334455667788",
        )

    command.downgrade(migration_db.config, PARENT_REVISION)

    with migration_db.engine.connect() as connection:
        unique = connection.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = :schema AND indexname = "
                "'ix_devices_dev_eui'"
            ),
            {"schema": migration_db.schema},
        ).scalar_one()
        assert "UNIQUE" in unique
    with migration_db.engine.begin() as connection:
        other = _create_application(migration_db, "Outra")
        with pytest.raises(sa.exc.IntegrityError):
            _insert_device(
                connection,
                app_id=other,
                dev_eui="1122334455667788",
            )
