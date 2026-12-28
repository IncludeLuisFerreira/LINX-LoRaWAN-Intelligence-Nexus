from uuid import uuid4

import grpc
import pytest
from linx_shared.clients.docker_provisioner import (
    ProvisionedApplication,
    ProvisionerClientError,
)
from linx_shared.jobs.constants import JOB_TYPE_PROVISION_APPLICATION
from linx_shared.jobs.handlers import PermanentJobError, TransientJobError
from linx_shared.models.job import Job

from jobs_worker.handlers.provision_application import (
    ProvisionApplicationHandler,
)


class FakeClient:
    def __init__(self, *, result=None, error=None, close_error=None) -> None:
        self.result = result
        self.error = error
        self.close_error = close_error
        self.requests: list[str] = []
        self.tenant_plans: list[str] = []
        self.closed = False

    def provision(
        self, app_id: str, *, tenant_plan: str = ""
    ) -> ProvisionedApplication:
        self.requests.append(app_id)
        self.tenant_plans.append(tenant_plan)
        if self.error is not None:
            raise self.error
        return self.result

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _job(subject_id=None) -> Job:
    return Job(
        type=JOB_TYPE_PROVISION_APPLICATION,
        tenant_id=uuid4(),
        subject_id=subject_id or uuid4(),
        payload={},
        command_exchange="linx.jobs",
        command_routing_key="provisioning.application.requested",
        deduplication_key=f"test:{uuid4()}",
    )


def _result() -> ProvisionedApplication:
    return ProvisionedApplication(
        container_id="container-1",
        port=8200,
        network="linx-app",
        image="linx-tenant-app:latest",
        status="running",
        created=True,
        mqtt_topic="application/x/device/+/event/up",
    )


def test_create_client_uses_provisioner_service_token(monkeypatch):
    from jobs_worker.handlers import provision_application as module

    captured: dict[str, object] = {}

    class RecordingClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(module, "DockerProvisionerClient", RecordingClient)
    monkeypatch.setattr(
        module.settings, "provisioner_grpc_host", "provisioner:50052"
    )
    monkeypatch.setattr(module.settings, "provisioner_service_token", "p" * 40)
    monkeypatch.setattr(
        module.settings, "provisioner_grpc_timeout_seconds", 7.5
    )
    monkeypatch.setattr(
        module.settings, "provisioner_grpc_ca_cert_path", "/certs/ca.crt"
    )
    monkeypatch.setattr(
        module.settings,
        "provisioner_grpc_client_cert_path",
        "/certs/client.crt",
    )
    monkeypatch.setattr(
        module.settings,
        "provisioner_grpc_client_key_path",
        "/certs/client.key",
    )
    monkeypatch.setattr(
        module.settings, "provisioner_grpc_allow_insecure", False
    )
    monkeypatch.setattr(module.settings, "environment", "development")

    client = module.ProvisionApplicationHandler()._create_client()

    assert isinstance(client, RecordingClient)
    assert captured == {
        "target": "provisioner:50052",
        "provisioner_service_token": "p" * 40,
        "timeout": 7.5,
        "ca_cert_path": "/certs/ca.crt",
        "client_cert_path": "/certs/client.crt",
        "client_key_path": "/certs/client.key",
        "allow_insecure": False,
        "environment": "development",
    }


def test_handler_returns_result_dict():
    client = FakeClient(result=_result())
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    result = handler.handle(_job())

    assert result == {
        "container_id": "container-1",
        "port": 8200,
        "network": "linx-app",
        "image": "linx-tenant-app:latest",
        "status": "running",
        "created": True,
        "mqtt_topic": "application/x/device/+/event/up",
    }
    assert client.closed is True


def test_handler_passes_subject_id_to_client():
    client = FakeClient(result=_result())
    subject_id = uuid4()
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    handler.handle(_job(subject_id))

    assert client.requests == [str(subject_id)]


def test_handler_maps_unavailable_to_transient():
    error = ProvisionerClientError(
        "unavailable",
        grpc_code=grpc.StatusCode.UNAVAILABLE,
    )
    client = FakeClient(error=error)
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    with pytest.raises(TransientJobError) as exc_info:
        handler.handle(_job())

    assert exc_info.value.grpc_code == "UNAVAILABLE"
    assert client.closed is True


def test_handler_maps_failed_precondition_to_permanent():
    error = ProvisionerClientError(
        "invalid",
        grpc_code=grpc.StatusCode.FAILED_PRECONDITION,
    )
    client = FakeClient(error=error)
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    with pytest.raises(PermanentJobError) as exc_info:
        handler.handle(_job())

    assert exc_info.value.grpc_code == "FAILED_PRECONDITION"
    assert client.closed is True


def test_handler_classifies_missing_grpc_code_as_transient():
    error = ProvisionerClientError("Service token is not configured")
    client = FakeClient(error=error)
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    with pytest.raises(TransientJobError) as exc_info:
        handler.handle(_job())

    assert exc_info.value.code == "provisioner_configuration_error"
    assert exc_info.value.grpc_code is None


def test_handler_close_error_does_not_mask_mapped_error():
    provision_error = ProvisionerClientError(
        "unavailable",
        grpc_code=grpc.StatusCode.UNAVAILABLE,
    )
    client = FakeClient(
        error=provision_error,
        close_error=RuntimeError("close failed"),
    )
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    with pytest.raises(TransientJobError) as exc_info:
        handler.handle(_job())

    assert exc_info.value.grpc_code == "UNAVAILABLE"
    assert client.closed is True


def test_handler_close_error_does_not_mask_success():
    client = FakeClient(
        result=_result(),
        close_error=RuntimeError("close failed"),
    )
    handler = ProvisionApplicationHandler(client_factory=lambda: client)

    result = handler.handle(_job())

    assert result["container_id"] == "container-1"
    assert client.closed is True


def test_handler_fails_permanent_when_application_gone(session_factory):
    client = FakeClient(result=_result())
    handler = ProvisionApplicationHandler(
        client_factory=lambda: client,
        session_factory=session_factory,
    )

    with pytest.raises(PermanentJobError) as exc_info:
        handler.handle(_job())

    assert exc_info.value.code == "application_not_found"
    assert client.requests == []
    assert client.closed is False


def test_handler_provisions_when_application_exists(
    session_factory, db_session
):
    from linx_shared.models.application import Application
    from linx_shared.models.tenant import Tenant

    tenant = Tenant(name=f"tenant-{uuid4()}")
    db_session.add(tenant)
    db_session.flush()
    application = Application(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Fazenda",
        description="",
    )
    db_session.add(application)
    db_session.flush()

    client = FakeClient(result=_result())
    handler = ProvisionApplicationHandler(
        client_factory=lambda: client,
        session_factory=session_factory,
    )

    result = handler.handle(_job(application.id))

    assert client.requests == [str(application.id)]
    assert result["container_id"] == "container-1"


def test_handler_propagates_whitelisted_tenant_plan(
    session_factory, db_session
):
    from linx_shared.models.application import Application
    from linx_shared.models.tenant import Tenant

    tenant = Tenant(name=f"tenant-{uuid4()}", tags={"plan": "standard"})
    db_session.add(tenant)
    db_session.flush()
    application = Application(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Fazenda",
        description="",
    )
    db_session.add(application)
    db_session.flush()

    client = FakeClient(result=_result())
    handler = ProvisionApplicationHandler(
        client_factory=lambda: client,
        session_factory=session_factory,
    )

    handler.handle(_job(application.id))

    assert client.tenant_plans == ["standard"]


def test_handler_ignores_unknown_tenant_plan(session_factory, db_session):
    from linx_shared.models.application import Application
    from linx_shared.models.tenant import Tenant

    tenant = Tenant(name=f"tenant-{uuid4()}", tags={"plan": "enterprise"})
    db_session.add(tenant)
    db_session.flush()
    application = Application(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Fazenda",
        description="",
    )
    db_session.add(application)
    db_session.flush()

    client = FakeClient(result=_result())
    handler = ProvisionApplicationHandler(
        client_factory=lambda: client,
        session_factory=session_factory,
    )

    handler.handle(_job(application.id))

    assert client.requests == [str(application.id)]
    assert client.tenant_plans == [""]
