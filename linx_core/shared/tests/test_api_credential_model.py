import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from linx_shared.models import ApiCredential, ApiRequestLog, Base


def _table(name):
    table = Base.metadata.tables.get(name)
    assert table is not None, f"{name} não registrada no metadata"
    return table


def _index_names(table):
    return {index.name for index in table.indexes}


def test_credential_table_registered():
    assert ApiCredential.__tablename__ == "api_credentials"
    assert _table("api_credentials") is ApiCredential.__table__


def test_credential_columns_exist():
    columns = _table("api_credentials").c
    assert set(columns.keys()) == {
        "id",
        "application_id",
        "name",
        "key_prefix",
        "key_hash",
        "hash_version",
        "scopes",
        "expires_at",
        "revoked_at",
        "last_used_at",
        "rotated_from_id",
        "created_by",
        "created_at",
    }


def test_credential_column_types():
    columns = _table("api_credentials").c
    assert isinstance(columns.id.type, PGUUID)
    assert isinstance(columns.application_id.type, PGUUID)
    assert isinstance(columns.name.type, String)
    assert columns.name.type.length == 100
    assert isinstance(columns.key_prefix.type, String)
    assert columns.key_prefix.type.length == 24
    assert isinstance(columns.key_hash.type, LargeBinary)
    assert isinstance(columns.hash_version.type, SmallInteger)
    assert isinstance(columns.scopes.type, JSONB)
    assert isinstance(columns.expires_at.type, DateTime)
    assert columns.expires_at.type.timezone is True
    assert isinstance(columns.revoked_at.type, DateTime)
    assert columns.revoked_at.type.timezone is True
    assert isinstance(columns.last_used_at.type, DateTime)
    assert columns.last_used_at.type.timezone is True
    assert isinstance(columns.rotated_from_id.type, PGUUID)
    assert isinstance(columns.created_by.type, PGUUID)
    assert isinstance(columns.created_at.type, DateTime)
    assert columns.created_at.type.timezone is True


def test_credential_id_is_uuid_primary_key():
    column = _table("api_credentials").c.id
    assert column.primary_key is True
    assert column.default.arg is not None
    assert column.default.arg.__name__ == uuid.uuid4.__name__


def test_credential_foreign_keys():
    columns = _table("api_credentials").c

    application_fk = next(iter(columns.application_id.foreign_keys))
    assert application_fk.target_fullname == "application.id"
    assert application_fk.ondelete == "CASCADE"
    assert columns.application_id.nullable is False
    assert columns.application_id.index is True

    rotated_fk = next(iter(columns.rotated_from_id.foreign_keys))
    assert rotated_fk.target_fullname == "api_credentials.id"
    assert rotated_fk.ondelete == "SET NULL"
    assert columns.rotated_from_id.nullable is True

    created_by_fk = next(iter(columns.created_by.foreign_keys))
    assert created_by_fk.target_fullname == "user.id"
    assert created_by_fk.ondelete == "SET NULL"
    assert columns.created_by.nullable is True


def test_credential_required_columns_are_not_nullable():
    columns = _table("api_credentials").c
    assert columns.name.nullable is False
    assert columns.key_prefix.nullable is False
    assert columns.key_hash.nullable is False
    assert columns.hash_version.nullable is False
    assert columns.scopes.nullable is False
    assert columns.created_at.nullable is False


def test_credential_optional_columns_are_nullable():
    columns = _table("api_credentials").c
    assert columns.expires_at.nullable is True
    assert columns.revoked_at.nullable is True
    assert columns.last_used_at.nullable is True
    assert columns.rotated_from_id.nullable is True
    assert columns.created_by.nullable is True


def test_credential_key_prefix_is_unique_and_indexed():
    column = _table("api_credentials").c.key_prefix
    assert column.unique is True
    assert column.index is True


def test_credential_scopes_default_and_check():
    column = _table("api_credentials").c.scopes
    assert column.default.arg(None) == []

    checks = [
        constraint
        for constraint in _table("api_credentials").constraints
        if isinstance(constraint, CheckConstraint)
    ]
    sqltexts = [str(constraint.sqltext) for constraint in checks]
    assert any("jsonb_typeof(scopes) = 'array'" in sql for sql in sqltexts)


def test_credential_hash_version_defaults_to_one():
    column = _table("api_credentials").c.hash_version
    assert column.default.arg == 1


def test_credential_application_revoked_index_exists():
    table = _table("api_credentials")
    matching = [
        index
        for index in table.indexes
        if isinstance(index, Index)
        and [column.name for column in index.columns]
        == ["application_id", "revoked_at"]
    ]
    assert (
        matching
    ), f"índice (application_id, revoked_at) ausente: {_index_names(table)}"


def test_request_log_table_registered():
    assert ApiRequestLog.__tablename__ == "api_request_log"
    assert _table("api_request_log") is ApiRequestLog.__table__


def test_request_log_columns_exist():
    columns = _table("api_request_log").c
    assert set(columns.keys()) == {
        "id",
        "credential_id",
        "application_id",
        "method",
        "path",
        "status_code",
        "latency_ms",
        "client_ip",
        "user_agent",
        "request_id",
        "created_at",
    }


def test_request_log_has_no_secret_columns():
    columns = set(_table("api_request_log").c.keys())
    forbidden = {
        "key_hash",
        "key_prefix",
        "authorization",
        "body",
        "headers",
        "query_string",
        "api_key",
        "secret",
    }
    assert columns.isdisjoint(forbidden)


def test_request_log_column_types():
    columns = _table("api_request_log").c
    assert isinstance(columns.id.type, BigInteger)
    assert isinstance(columns.credential_id.type, PGUUID)
    assert isinstance(columns.application_id.type, PGUUID)
    assert isinstance(columns.method.type, String)
    assert columns.method.type.length == 10
    assert isinstance(columns.path.type, Text)
    assert isinstance(columns.status_code.type, Integer)
    assert isinstance(columns.latency_ms.type, Integer)
    assert isinstance(columns.client_ip.type, INET)
    assert isinstance(columns.user_agent.type, Text)
    assert isinstance(columns.request_id.type, PGUUID)
    assert isinstance(columns.created_at.type, DateTime)
    assert columns.created_at.type.timezone is True


def test_request_log_id_is_bigserial_primary_key():
    column = _table("api_request_log").c.id
    assert column.primary_key is True
    assert column.autoincrement is True
    assert column.default is None


def test_request_log_foreign_keys_set_null():
    columns = _table("api_request_log").c

    credential_fk = next(iter(columns.credential_id.foreign_keys))
    assert credential_fk.target_fullname == "api_credentials.id"
    assert credential_fk.ondelete == "SET NULL"
    assert columns.credential_id.nullable is True

    application_fk = next(iter(columns.application_id.foreign_keys))
    assert application_fk.target_fullname == "application.id"
    assert application_fk.ondelete == "SET NULL"
    assert columns.application_id.nullable is True


def test_request_log_required_columns_are_not_nullable():
    columns = _table("api_request_log").c
    assert columns.method.nullable is False
    assert columns.path.nullable is False
    assert columns.status_code.nullable is False
    assert columns.latency_ms.nullable is False
    assert columns.created_at.nullable is False


def test_request_log_optional_columns_are_nullable():
    columns = _table("api_request_log").c
    assert columns.credential_id.nullable is True
    assert columns.application_id.nullable is True
    assert columns.client_ip.nullable is True
    assert columns.user_agent.nullable is True
    assert columns.request_id.nullable is True


def test_request_log_created_at_is_indexed():
    table = _table("api_request_log")
    assert any(
        [column.name for column in index.columns] == ["created_at"]
        for index in table.indexes
    ), f"índice created_at ausente: {_index_names(table)}"


def test_request_log_composite_indexes_exist():
    table = _table("api_request_log")
    pairs = {
        tuple(column.name for column in index.columns)
        for index in table.indexes
    }
    assert ("application_id", "created_at") in pairs
    assert ("credential_id", "created_at") in pairs
