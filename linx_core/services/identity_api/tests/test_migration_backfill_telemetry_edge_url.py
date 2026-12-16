"""Teste da migration d3e4f5a6b7c8 (backfill de telemetry_edge_url)."""

import uuid
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PREVIOUS = "c2d3e4f5a6b7"
HEAD = "d3e4f5a6b7c8"


def test_upgrade_backfills_null_or_blank_telemetry_edge_url(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_edge_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(shared_settings.database_url)
    with admin.begin() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    separator = "&" if "?" in shared_settings.database_url else "?"
    schema_url = (
        f"{shared_settings.database_url}{separator}"
        f"options=-csearch_path={schema}"
    )
    monkeypatch.setattr(shared_settings, "database_url", schema_url)
    config = Config(str(ALEMBIC_INI))
    engine = sa.create_engine(schema_url)
    try:
        command.upgrade(config, PREVIOUS)

        tenant_id = uuid.uuid4()
        app_null = uuid.uuid4()
        app_blank = uuid.uuid4()
        app_kept = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO tenant (id, created_at, updated_at, name, "
                    "description, can_have_gateways, max_gateway_count, "
                    "max_device_count, private_gateways_up, "
                    "private_gateways_down, tags) VALUES "
                    "(:id, now(), now(), 'tenant-migration-test', '', false, "
                    "0, 0, false, false, '{}'::jsonb)"
                ),
                {"id": tenant_id},
            )
            for app_id in (app_null, app_blank, app_kept):
                connection.execute(
                    sa.text(
                        "INSERT INTO application (id, tenant_id, created_at, "
                        "updated_at, name, description, tags) VALUES "
                        "(:id, :tenant_id, now(), now(), "
                        "'app-migration-test', "
                        "'', '{}'::jsonb)"
                    ),
                    {"id": app_id, "tenant_id": tenant_id},
                )
            connection.execute(
                sa.text(
                    "INSERT INTO application_instances "
                    "(id, app_id, status, telemetry_edge_url) VALUES "
                    "(:id, :app_id, 'pending', :url)"
                ),
                [
                    {"id": uuid.uuid4(), "app_id": app_null, "url": None},
                    {"id": uuid.uuid4(), "app_id": app_blank, "url": "  "},
                    {
                        "id": uuid.uuid4(),
                        "app_id": app_kept,
                        "url": "http://edge-custom:9000",
                    },
                ],
            )

        command.upgrade(config, HEAD)

        with engine.connect() as connection:
            rows = dict(
                connection.execute(
                    sa.text(
                        "SELECT app_id, telemetry_edge_url "
                        "FROM application_instances"
                    )
                ).all()
            )
        assert rows[app_null] == f"http://telemetry-edge-{app_null}:8000"
        assert rows[app_blank] == f"http://telemetry-edge-{app_blank}:8000"
        assert rows[app_kept] == "http://edge-custom:9000"
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
