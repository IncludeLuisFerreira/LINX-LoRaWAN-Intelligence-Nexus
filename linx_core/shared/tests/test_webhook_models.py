import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.schema import CreateIndex

from linx_shared.models import Base, WebhookDelivery, WebhookEndpoint


def _table(name):
    table = Base.metadata.tables.get(name)
    assert table is not None, f"{name} não registrada no metadata"
    return table


def _index_names(table):
    return {index.name for index in table.indexes}


def _index_ddl(table, name):
    index = next(
        (candidate for candidate in table.indexes if candidate.name == name),
        None,
    )
    assert index is not None, f"índice {name} ausente: {_index_names(table)}"
    return index, str(CreateIndex(index).compile(dialect=postgresql.dialect()))


def test_endpoint_table_registered():
    assert WebhookEndpoint.__tablename__ == "webhook_endpoints"
    assert _table("webhook_endpoints") is WebhookEndpoint.__table__


def test_endpoint_columns():
    columns = _table("webhook_endpoints").c
    assert set(columns.keys()) == {
        "id",
        "application_id",
        "credential_id",
        "url",
        "secret",
        "events",
        "enabled",
        "created_at",
        "updated_at",
    }


def test_endpoint_column_types():
    columns = _table("webhook_endpoints").c
    assert isinstance(columns.id.type, PGUUID)
    assert isinstance(columns.application_id.type, PGUUID)
    assert isinstance(columns.credential_id.type, PGUUID)
    assert isinstance(columns.url.type, Text)
    assert isinstance(columns.secret.type, LargeBinary)
    assert isinstance(columns.events.type, JSONB)
    assert isinstance(columns.enabled.type, Boolean)
    assert isinstance(columns.created_at.type, DateTime)
    assert columns.created_at.type.timezone is True
    assert isinstance(columns.updated_at.type, DateTime)
    assert columns.updated_at.type.timezone is True


def test_endpoint_id_is_uuid_primary_key():
    column = _table("webhook_endpoints").c.id
    assert column.primary_key is True
    assert column.default.arg is not None
    assert column.default.arg.__name__ == uuid.uuid4.__name__


def test_endpoint_foreign_keys():
    columns = _table("webhook_endpoints").c

    application_fk = next(iter(columns.application_id.foreign_keys))
    assert application_fk.target_fullname == "application.id"
    assert application_fk.ondelete == "CASCADE"
    assert columns.application_id.nullable is False
    assert columns.application_id.index is True

    credential_fk = next(iter(columns.credential_id.foreign_keys))
    assert credential_fk.target_fullname == "api_credentials.id"
    assert credential_fk.ondelete == "SET NULL"
    assert columns.credential_id.nullable is True


def test_endpoint_required_columns_are_not_nullable():
    columns = _table("webhook_endpoints").c
    assert columns.url.nullable is False
    assert columns.secret.nullable is False
    assert columns.events.nullable is False
    assert columns.enabled.nullable is False
    assert columns.created_at.nullable is False
    assert columns.updated_at.nullable is False


def test_endpoint_events_default_and_enabled_default():
    columns = _table("webhook_endpoints").c
    assert columns.events.default.arg(None) == ["up"]
    assert columns.enabled.default.arg is True


def test_endpoint_application_enabled_index():
    index, ddl = _index_ddl(
        _table("webhook_endpoints"), "ix_webhook_endpoints_application_enabled"
    )
    assert [column.name for column in index.columns] == [
        "application_id",
        "enabled",
    ]
    assert "application_id" in ddl
    assert "enabled" in ddl


def test_delivery_table_registered():
    assert WebhookDelivery.__tablename__ == "webhook_deliveries"
    assert _table("webhook_deliveries") is WebhookDelivery.__table__


def test_delivery_columns():
    columns = _table("webhook_deliveries").c
    assert set(columns.keys()) == {
        "id",
        "webhook_id",
        "application_id",
        "event_id",
        "event_type",
        "status",
        "attempts",
        "last_status_code",
        "last_error",
        "next_attempt_at",
        "created_at",
        "completed_at",
    }


def test_delivery_column_types():
    columns = _table("webhook_deliveries").c
    assert isinstance(columns.id.type, BigInteger)
    assert isinstance(columns.webhook_id.type, PGUUID)
    assert isinstance(columns.application_id.type, PGUUID)
    assert isinstance(columns.event_id.type, PGUUID)
    assert isinstance(columns.event_type.type, String)
    assert columns.event_type.type.length == 32
    assert isinstance(columns.status.type, String)
    assert columns.status.type.length == 16
    assert isinstance(columns.attempts.type, SmallInteger)
    assert isinstance(columns.last_status_code.type, Integer)
    assert isinstance(columns.last_error.type, Text)
    assert isinstance(columns.next_attempt_at.type, DateTime)
    assert columns.next_attempt_at.type.timezone is True
    assert isinstance(columns.created_at.type, DateTime)
    assert columns.created_at.type.timezone is True
    assert isinstance(columns.completed_at.type, DateTime)
    assert columns.completed_at.type.timezone is True


def test_delivery_id_is_bigserial_primary_key():
    column = _table("webhook_deliveries").c.id
    assert column.primary_key is True
    assert column.autoincrement is True
    assert column.default is None


def test_delivery_foreign_keys():
    columns = _table("webhook_deliveries").c

    webhook_fk = next(iter(columns.webhook_id.foreign_keys))
    assert webhook_fk.target_fullname == "webhook_endpoints.id"
    assert webhook_fk.ondelete == "CASCADE"
    assert columns.webhook_id.nullable is False

    application_fk = next(iter(columns.application_id.foreign_keys))
    assert application_fk.target_fullname == "application.id"
    assert application_fk.ondelete == "CASCADE"
    assert columns.application_id.nullable is False


def test_delivery_required_columns_are_not_nullable():
    columns = _table("webhook_deliveries").c
    assert columns.event_id.nullable is False
    assert columns.event_type.nullable is False
    assert columns.status.nullable is False
    assert columns.attempts.nullable is False
    assert columns.created_at.nullable is False


def test_delivery_optional_columns_are_nullable():
    columns = _table("webhook_deliveries").c
    assert columns.last_status_code.nullable is True
    assert columns.last_error.nullable is True
    assert columns.next_attempt_at.nullable is True
    assert columns.completed_at.nullable is True


def test_delivery_attempts_defaults_to_zero():
    column = _table("webhook_deliveries").c.attempts
    assert column.default.arg == 0


def test_delivery_created_at_is_indexed():
    table = _table("webhook_deliveries")
    assert any(
        [column.name for column in index.columns] == ["created_at"]
        for index in table.indexes
    ), f"índice created_at ausente: {_index_names(table)}"


def test_delivery_webhook_created_index_is_descending():
    _, ddl = _index_ddl(
        _table("webhook_deliveries"), "ix_webhook_deliveries_webhook_created"
    )
    assert "webhook_id" in ddl
    assert "created_at DESC" in ddl


def test_delivery_retry_partial_index():
    index, ddl = _index_ddl(
        _table("webhook_deliveries"),
        "ix_webhook_deliveries_retry_pending",
    )
    assert [column.name for column in index.columns] == ["next_attempt_at"]
    where = index.dialect_options["postgresql"]["where"]
    assert "status IN ('pending','failed')" in str(where)
    assert "WHERE" in ddl


def test_delivery_application_created_index_is_descending():
    _, ddl = _index_ddl(
        _table("webhook_deliveries"),
        "ix_webhook_deliveries_application_created",
    )
    assert "application_id" in ddl
    assert "created_at DESC" in ddl
