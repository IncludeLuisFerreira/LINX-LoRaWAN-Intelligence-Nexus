"""Testes de configuração do telemetry_edge do tenant."""

from __future__ import annotations

import re

import pytest
from linx_shared.core.rabbitmq import tenant_namespace_regex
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
    assert settings.edge_queue_name == "linx.telemetry.app-a.edge"
    assert settings.rabbit_exchange == "linx.telemetry.app-a"
    assert settings.edge_binding_key == "application.app-a.#"
    assert settings.canonical_exchange == "linx.telemetry.app-a.events"
    assert settings.canonical_binding_key == "tenant.app-a.canonical"
    assert settings.ext_redis_url == "redis://localhost:6379/0"


def test_tenant_resources_match_tenant_namespace():
    settings = ConsumerSettings(_env_file=None, app_id="app-a")
    regex = tenant_namespace_regex(settings.app_id)
    for name in (
        settings.edge_queue_name,
        settings.rabbit_exchange,
        settings.canonical_exchange,
    ):
        assert re.match(regex, name), name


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


def test_repr_redacts_secrets():
    settings = ConsumerSettings(
        _env_file=None,
        app_id="app-a",
        db_password="super-secret-db-pass",
        edge_service_token="super-secret-edge-token",
        stream_ticket_secret="super-secret-ticket-key",
    )

    rendered = f"{settings!r}\n{settings}"
    assert "super-secret-db-pass" not in rendered
    assert "super-secret-edge-token" not in rendered
    assert "super-secret-ticket-key" not in rendered
