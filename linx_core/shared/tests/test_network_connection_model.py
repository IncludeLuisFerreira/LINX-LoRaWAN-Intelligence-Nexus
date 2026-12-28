"""Testes do modelo ``NetworkConnection`` e do vínculo em ``Device`` (#376)."""

from sqlalchemy import CheckConstraint, UniqueConstraint

from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection

EXPECTED_COLUMNS = {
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
}


def test_network_connection_columns() -> None:
    columns = {column.name for column in NetworkConnection.__table__.columns}

    assert EXPECTED_COLUMNS <= columns


def test_provider_type_check() -> None:
    checks = [
        str(constraint.sqltext)
        for constraint in NetworkConnection.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    provider_checks = [item for item in checks if "provider_type" in item]

    assert provider_checks, "CheckConstraint de provider_type ausente"
    sql = provider_checks[0]
    for value in ("chirpstack", "ttn", "everynet", "generic_ingest"):
        assert value in sql


def test_unique_constraints() -> None:
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in NetworkConnection.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }

    assert ("app_id", "name") in unique_columns
    assert ("ingest_token_hash",) in unique_columns


def test_device_new_columns() -> None:
    columns = {column.name: column for column in Device.__table__.columns}

    assert "network_connection_id" in columns
    assert "external_provider_device_id" in columns
    assert columns["network_connection_id"].nullable is True
    assert columns["external_provider_device_id"].nullable is True


def test_device_unique_link_constraint() -> None:
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in Device.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }

    assert (
        "network_connection_id",
        "external_provider_device_id",
    ) in unique_columns
    assert ("app_id", "dev_eui") in unique_columns
