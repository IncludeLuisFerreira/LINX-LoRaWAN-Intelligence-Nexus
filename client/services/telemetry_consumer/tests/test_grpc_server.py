from uuid import uuid4

import grpc
import pytest
from fastapi.testclient import TestClient
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.security.secrets import derive_app_service_token

from telemetry_consumer.app import create_app
from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.grpc_server import (
    UPSERT_RULE_QUERY,
    TenantAgentServicer,
)

APP_A = "app-abc123"
APP_B = "app-other"
PEPPER = "consumer-test-pepper-0123456789abcdef"
TOKEN_A = derive_app_service_token(APP_A, PEPPER)
TOKEN_B = derive_app_service_token(APP_B, PEPPER)


class RecordingConnection:
    def __init__(self, pool):
        self.pool = pool

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, query, *args):
        self.pool.executions.append((query, args))
        if self.pool.error is not None:
            raise self.pool.error
        return "OK"

    async def fetchval(self, query, *args):
        self.pool.executions.append((query, args))
        if self.pool.error is not None:
            raise self.pool.error
        return self.pool.fetchval_result


class RecordingPool:
    def __init__(self, error=None, fetchval_result="ok"):
        self.error = error
        self.fetchval_result = fetchval_result
        self.executions = []

    def acquire(self):
        return RecordingConnection(self)

    async def fetchval(self, query):
        return 1

    async def close(self):
        pass


class FakeRepository:
    def __init__(self):
        self.invalidated = 0

    def invalidate(self):
        self.invalidated += 1


class FakeContext:
    def __init__(self, token=None):
        self.token = token
        self.aborts = []

    def invocation_metadata(self):
        if self.token is None:
            return ()
        return (("authorization", f"Bearer {self.token}"),)

    async def abort(self, code, details):
        self.aborts.append((code, details))
        raise PermissionError(details)


class FakeConsumer:
    connected = True

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def health(self):
        return {
            "rabbitmq_connected": True,
            "processed": 0,
            "failed": 0,
            "dead_lettered": 0,
            "reconnects": 0,
            "last_processed_at": None,
            "last_error": None,
        }


async def _fake_probe(**kwargs):
    return True


def _servicer(pool, repository, app_id=APP_A, token=TOKEN_A):
    async def ensure_pool():
        return pool

    return TenantAgentServicer(
        app_id=app_id,
        app_service_token=token,
        ensure_pool=ensure_pool,
        repository=repository,
    )


def _rule_request(**overrides):
    payload = {
        "id": str(uuid4()),
        "sensor_field": "temperatura",
        "operator": ">",
        "threshold": 40.0,
        "action_type": "downlink",
    }
    payload.update(overrides)
    return linx_agent_pb2.Rule(**payload)


async def test_sync_rule_upserts_and_invalidates_cache():
    pool = RecordingPool()
    repository = FakeRepository()
    servicer = _servicer(pool, repository)
    request = _rule_request()

    response = await servicer.SyncRule(request, FakeContext(TOKEN_A))

    assert response.ok is True
    assert repository.invalidated == 1
    query, args = pool.executions[0]
    assert "INSERT INTO rules" in query
    assert str(args[0]) == request.id
    assert args[1] == "app-abc123"
    assert args[3] == ">"
    assert args[4] == 40.0


async def test_sync_rule_upsert_never_reassigns_app_id():
    assert "app_id = EXCLUDED.app_id," not in UPSERT_RULE_QUERY
    assert "WHERE rules.app_id = EXCLUDED.app_id" in UPSERT_RULE_QUERY
    assert "RETURNING id" in UPSERT_RULE_QUERY


async def test_sync_rule_rejects_rule_id_from_another_application():
    pool = RecordingPool(fetchval_result=None)
    repository = FakeRepository()
    servicer = _servicer(pool, repository)
    request = _rule_request()

    response = await servicer.SyncRule(request, FakeContext(TOKEN_A))

    assert response.ok is False
    assert response.error == "rule belongs to another application"
    assert repository.invalidated == 0
    query, args = pool.executions[0]
    assert query == UPSERT_RULE_QUERY
    assert str(args[0]) == request.id
    assert args[1] == APP_A


async def test_sync_rule_rejects_invalid_operator():
    pool = RecordingPool()
    servicer = _servicer(pool, FakeRepository())

    response = await servicer.SyncRule(
        _rule_request(operator="~="), FakeContext(TOKEN_A)
    )

    assert response.ok is False
    assert "operador" in response.error
    assert pool.executions == []


async def test_sync_rule_reports_database_failure():
    pool = RecordingPool(error=RuntimeError("db down"))
    servicer = _servicer(pool, FakeRepository())

    response = await servicer.SyncRule(_rule_request(), FakeContext(TOKEN_A))

    assert response.ok is False
    assert "db down" in response.error


async def test_sync_rule_reports_unavailable_database():
    servicer = _servicer(None, FakeRepository())

    response = await servicer.SyncRule(_rule_request(), FakeContext(TOKEN_A))

    assert response.ok is False
    assert response.error == "database unavailable"


async def test_delete_rule_removes_row_and_invalidates_cache():
    pool = RecordingPool()
    repository = FakeRepository()
    servicer = _servicer(pool, repository)
    rule_id = uuid4()

    response = await servicer.DeleteRule(
        linx_agent_pb2.RuleId(id=str(rule_id)), FakeContext(TOKEN_A)
    )

    assert response.ok is True
    assert repository.invalidated == 1
    query, args = pool.executions[0]
    assert "DELETE FROM rules" in query
    assert str(args[0]) == str(rule_id)
    assert args[1] == "app-abc123"


async def test_delete_rule_rejects_invalid_id():
    pool = RecordingPool()
    servicer = _servicer(pool, FakeRepository())

    response = await servicer.DeleteRule(
        linx_agent_pb2.RuleId(id="not-a-uuid"), FakeContext(TOKEN_A)
    )

    assert response.ok is False
    assert response.error == "invalid rule id"
    assert pool.executions == []


async def test_receiver_rejects_missing_or_wrong_token():
    pool = RecordingPool()
    servicer = _servicer(pool, FakeRepository())

    context = FakeContext(token="wrong-token")
    with pytest.raises(PermissionError):
        await servicer.SyncRule(_rule_request(), context)

    assert context.aborts[0][0] == grpc.StatusCode.UNAUTHENTICATED
    assert pool.executions == []


async def test_receiver_rejects_token_from_another_application():
    pool = RecordingPool()
    servicer = _servicer(pool, FakeRepository(), app_id=APP_A, token=TOKEN_A)

    for call in (
        lambda ctx: servicer.SyncRule(_rule_request(), ctx),
        lambda ctx: servicer.DeleteRule(
            linx_agent_pb2.RuleId(id=str(uuid4())), ctx
        ),
    ):
        context = FakeContext(token=TOKEN_B)
        with pytest.raises(PermissionError):
            await call(context)
        assert context.aborts[0][0] == grpc.StatusCode.UNAUTHENTICATED

    assert pool.executions == []


async def test_receiver_fails_closed_without_configured_token():
    pool = RecordingPool()
    servicer = _servicer(pool, FakeRepository(), token="")
    context = FakeContext(TOKEN_A)

    with pytest.raises(PermissionError):
        await servicer.DeleteRule(
            linx_agent_pb2.RuleId(id=str(uuid4())), context
        )

    assert context.aborts[0][0] == grpc.StatusCode.UNAUTHENTICATED


def test_app_starts_grpc_receiver_when_token_configured():
    pool = RecordingPool()

    async def pool_factory(**kwargs):
        return pool

    settings = ConsumerSettings(
        app_id=APP_A,
        app_service_token=TOKEN_A,
        tenant_agent_grpc_port=0,
    )
    app = create_app(
        settings=settings,
        pool_factory=pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_fake_probe,
    )

    with TestClient(app):
        port = app.state.tenant_agent_grpc_port
        assert app.state.tenant_agent_grpc_server is not None
        assert port > 0

        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        try:
            stub = linx_agent_pb2_grpc.AgentBridgeStub(channel)
            ack = stub.SyncRule(
                _rule_request(),
                timeout=2.0,
                metadata=[("authorization", f"Bearer {TOKEN_A}")],
            )
        finally:
            channel.close()

        assert ack.ok is True
        assert len(pool.executions) == 1


def test_app_does_not_start_receiver_without_token():
    async def pool_factory(**kwargs):
        return RecordingPool()

    settings = ConsumerSettings(tenant_agent_grpc_port=0)
    app = create_app(
        settings=settings,
        pool_factory=pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_fake_probe,
    )

    with TestClient(app):
        assert app.state.tenant_agent_grpc_server is None
