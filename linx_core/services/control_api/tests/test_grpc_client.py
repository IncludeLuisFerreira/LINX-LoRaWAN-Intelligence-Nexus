from concurrent import futures
from uuid import uuid4

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token

from control_api.config import settings
from control_api.grpc_client import (
    RuleSyncClient,
    RuleSyncError,
    TenantAgentTargetResolver,
)

APP_PEPPER = "control-app-pepper-0123456789abcdef"


class FakeTenantServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    def __init__(self, ack):
        self.ack = ack
        self.requests = []
        self.deletions = []
        self.metadata = []

    def SyncRule(self, request, context):
        self.requests.append(request)
        self.metadata.append(dict(context.invocation_metadata()))
        return self.ack

    def DeleteRule(self, request, context):
        self.deletions.append(request)
        self.metadata.append(dict(context.invocation_metadata()))
        return self.ack


@pytest.fixture
def fake_tenant_server():
    servicer = FakeTenantServicer(linx_agent_pb2.Ack(ok=True))
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield servicer, f"127.0.0.1:{port}"
    finally:
        server.stop(0)


class FakeRule:
    id = uuid4()
    application_id = uuid4()
    sensor_field = "temperatura"
    operator = ">"
    threshold = 40.0
    action_type = "downlink"


def _client(target, *, pepper=APP_PEPPER, allow_insecure=True):
    return RuleSyncClient(
        target_override=target,
        timeout=2.0,
        app_service_token_pepper=pepper,
        allow_insecure=allow_insecure,
    )


def test_sync_rule_sends_proto_payload(fake_tenant_server):
    servicer, target = fake_tenant_server
    client = _client(target)
    client.sync(FakeRule(), db=None)
    assert len(servicer.requests) == 1
    request = servicer.requests[0]
    assert request.id == str(FakeRule.id)
    assert request.sensor_field == "temperatura"
    assert request.operator == ">"
    assert request.threshold == 40.0
    assert request.action_type == "downlink"


def test_sync_rule_sends_token_derived_from_application(fake_tenant_server):
    servicer, target = fake_tenant_server
    _client(target).sync(FakeRule(), db=None)
    expected = derive_app_service_token(
        str(FakeRule.application_id), APP_PEPPER
    )
    assert servicer.metadata[0]["authorization"] == f"Bearer {expected}"


def test_sync_rule_tokens_differ_per_application(fake_tenant_server):
    servicer, target = fake_tenant_server
    client = _client(target)
    first = FakeRule()
    first.application_id = uuid4()
    second = FakeRule()
    second.application_id = uuid4()
    client.sync(first, db=None)
    client.sync(second, db=None)
    first_token = servicer.metadata[0]["authorization"]
    second_token = servicer.metadata[1]["authorization"]
    assert first_token != second_token


def test_sync_rule_fails_closed_without_pepper(
    monkeypatch, fake_tenant_server
):
    servicer, target = fake_tenant_server
    monkeypatch.setattr(settings, "app_service_token_pepper", "")
    client = RuleSyncClient(
        target_override=target,
        timeout=2.0,
        allow_insecure=True,
    )
    with pytest.raises(RuleSyncError, match="APP_SERVICE_TOKEN_PEPPER"):
        client.sync(FakeRule(), db=None)
    assert servicer.requests == []


def test_sync_rule_treats_ack_false_as_failure():
    servicer = FakeTenantServicer(
        linx_agent_pb2.Ack(ok=False, error="regra inválida")
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        client = _client(f"127.0.0.1:{port}")
        with pytest.raises(RuleSyncError, match="regra inválida"):
            client.sync(FakeRule(), db=None)
    finally:
        server.stop(0)


def test_delete_rule_sends_rule_id(fake_tenant_server):
    servicer, target = fake_tenant_server
    _client(target).delete(FakeRule.id, FakeRule.application_id, db=None)
    assert len(servicer.deletions) == 1
    assert servicer.deletions[0].id == str(FakeRule.id)
    expected = derive_app_service_token(
        str(FakeRule.application_id), APP_PEPPER
    )
    assert servicer.metadata[0]["authorization"] == f"Bearer {expected}"


def test_delete_rule_treats_ack_false_as_failure():
    servicer = FakeTenantServicer(
        linx_agent_pb2.Ack(ok=False, error="regra não encontrada")
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        client = _client(f"127.0.0.1:{port}")
        with pytest.raises(RuleSyncError, match="regra não encontrada"):
            client.delete(FakeRule.id, FakeRule.application_id, db=None)
    finally:
        server.stop(0)


def test_delete_rule_transport_error_becomes_rule_sync_error():
    client = _client("127.0.0.1:1")
    with pytest.raises(RuleSyncError):
        client.delete(FakeRule.id, FakeRule.application_id, db=None)


def test_sync_rule_transport_error_becomes_rule_sync_error():
    client = _client("127.0.0.1:1")
    with pytest.raises(RuleSyncError):
        client.sync(FakeRule(), db=None)


def test_token_refused_over_insecure_channel():
    client = _client("127.0.0.1:1", allow_insecure=False)
    with pytest.raises(RuleSyncError, match="insecure"):
        client.sync(FakeRule(), db=None)


def test_resolver_uses_explicit_override(monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "tenant:50053")
    assert (
        TenantAgentTargetResolver().resolve(uuid4(), db=None) == "tenant:50053"
    )


def test_resolver_uses_application_instance(db_session, monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "")
    monkeypatch.setattr(settings, "tenant_agent_grpc_port", 50053)
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()
    db_session.add(ApplicationInstance(app_id=application.id, host="tenant-a"))
    db_session.commit()
    assert (
        TenantAgentTargetResolver().resolve(application.id, db_session)
        == "tenant-a:50053"
    )


def test_resolver_without_host_raises(db_session, monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "")
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    with pytest.raises(RuleSyncError, match="endpoint unavailable"):
        TenantAgentTargetResolver().resolve(application.id, db_session)
