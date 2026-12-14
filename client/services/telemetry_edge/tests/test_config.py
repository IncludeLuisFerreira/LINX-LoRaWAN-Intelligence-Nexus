"""Testes de configuração do telemetry_edge do tenant."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from telemetry_edge.config import ConsumerSettings


def test_store_dsn_built_from_db_fields():
    settings = ConsumerSettings(
        _env_file=None,
        app_id="app-a",
        db_host="db.internal",
        db_port=6543,
        db_user="linx",
        db_password="tenant-pass",
        db_name="tenantdb",
    )

    assert settings.store_dsn == (
        "postgresql://linx:tenant-pass@db.internal:6543/tenantdb"
    )


def test_defaults_are_tenant_scoped():
    settings = ConsumerSettings(_env_file=None, app_id="app-a")

    assert settings.store_schema == "public"
    assert settings.db_host == "timescaledb"
    assert settings.db_port == 5432
    assert settings.db_user == "tenant"
    assert settings.db_name == "tenantdb"
    assert settings.stream_ticket_ttl_seconds == 60


def test_empty_app_id_fails():
    with pytest.raises(ValidationError, match="APP_ID"):
        ConsumerSettings(_env_file=None, app_id="")


def test_whitespace_app_id_fails():
    with pytest.raises(ValidationError, match="APP_ID"):
        ConsumerSettings(_env_file=None, app_id="   ")


def test_env_app_id_empty_fails(monkeypatch):
    monkeypatch.setenv("APP_ID", "")
    with pytest.raises(ValidationError, match="APP_ID"):
        ConsumerSettings(_env_file=None)
