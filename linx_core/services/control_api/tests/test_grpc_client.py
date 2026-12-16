from concurrent import futures
from uuid import uuid4

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant

from control_api.config import settings
from control_api.grpc_client import (
    RuleSyncClient,
    RuleSyncError,
    TenantAgentTargetResolver,
)


class FakeTenantServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    def __init__(self, ack):
        self.ack = ack
        self.requests = []
        self.deletions = []

    def SyncRule(self, request, context):
        self.requests.append(request)
        return self.ack

    def DeleteRule(self, request, context):
        self.deletions.append(request)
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


def test_sync_rule_sends_proto_payload(fake_tenant_server):
    servicer, target = fake_tenant_server
    client = RuleSyncClient(target_override=target, timeout=2.0)
    client.sync(FakeRule(), db=None)
    assert len(servicer.requests) == 1
    request = servicer.requests[0]
    assert request.id == str(FakeRule.id)
    assert request.sensor_field == "temperatura"
    assert request.operator == ">"
    assert request.threshold == 40.0
    assert request.action_type == "downlink"


def test_sync_rule_treats_ack_false_as_failure():
    servicer = FakeTenantServicer(
        linx_agent_pb2.Ack(ok=False, error="regra inválida")
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        client = RuleSyncClient(
            target_override=f"127.0.0.1:{port}", timeout=2.0
        )
        with pytest.raises(RuleSyncError, match="regra inválida"):
            client.sync(FakeRule(), db=None)
    finally:
        server.stop(0)


def test_delete_rule_sends_rule_id(fake_tenant_server):
    servicer, target = fake_tenant_server
    client = RuleSyncClient(target_override=target, timeout=2.0)
    client.delete(FakeRule.id, FakeRule.application_id, db=None)
    assert len(servicer.deletions) == 1
    assert servicer.deletions[0].id == str(FakeRule.id)


def test_delete_rule_treats_ack_false_as_failure():
    servicer = FakeTenantServicer(
        linx_agent_pb2.Ack(ok=False, error="regra não encontrada")
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        client = RuleSyncClient(
            target_override=f"127.0.0.1:{port}", timeout=2.0
        )
        with pytest.raises(RuleSyncError, match="regra não encontrada"):
            client.delete(FakeRule.id, FakeRule.application_id, db=None)
    finally:
        server.stop(0)


def test_delete_rule_transport_error_becomes_rule_sync_error():
    client = RuleSyncClient(target_override="127.0.0.1:1", timeout=0.2)
    with pytest.raises(RuleSyncError):
        client.delete(FakeRule.id, FakeRule.application_id, db=None)


def test_sync_rule_transport_error_becomes_rule_sync_error():
    client = RuleSyncClient(target_override="127.0.0.1:1", timeout=0.2)
    with pytest.raises(RuleSyncError):
        client.sync(FakeRule(), db=None)


def test_service_token_refused_over_insecure_channel():
    client = RuleSyncClient(
        target_override="127.0.0.1:1",
        timeout=0.2,
        service_token="segredo-do-tenant",
    )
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
