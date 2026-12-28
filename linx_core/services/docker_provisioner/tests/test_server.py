from concurrent import futures
from unittest.mock import MagicMock

import docker
import grpc
import pytest
import requests
from linx_shared.app_service_token import derive_app_service_token
from linx_shared.grpc import (
    linx_docker_provisioner_pb2,
    linx_docker_provisioner_pb2_grpc,
)

from docker_provisioner import server as server_module
from docker_provisioner.config import settings
from docker_provisioner.server import (
    DockerProvisionerServicer,
    authorize,
    create_server,
    ensure_grpc_transport,
    ensure_service_token,
)
from tests.fakes import FakeDockerClient

CONTROL_PLANE_TOKEN = "test-service-token-0123456789abcdef"
APP_PEPPER = "test-app-pepper-0123456789abcdef"
PROVISIONER_TOKEN = "test-provisioner-token-0123456789abcdef"
AUTH_METADATA = [("authorization", f"Bearer {PROVISIONER_TOKEN}")]
APP_ID = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"


class AbortError(Exception):
    """Levantado pelo contexto fake quando context.abort é chamado."""


class FakeContext:
    def __init__(self, metadata=None) -> None:
        self.aborted: tuple[grpc.StatusCode, str] | None = None
        self._metadata = AUTH_METADATA if metadata is None else metadata

    def abort(self, code: grpc.StatusCode, details: str) -> None:
        self.aborted = (code, details)
        raise AbortError(details)

    def invocation_metadata(self):
        return self._metadata


@pytest.fixture(autouse=True)
def app_service_token_pepper(monkeypatch):
    monkeypatch.setattr(settings, "app_service_token_pepper", APP_PEPPER)


@pytest.fixture(autouse=True)
def control_plane_service_token(monkeypatch):
    monkeypatch.setattr(settings, "service_token", CONTROL_PLANE_TOKEN)


@pytest.fixture(autouse=True)
def provisioner_service_token(monkeypatch):
    monkeypatch.setattr(
        settings, "provisioner_service_token", PROVISIONER_TOKEN
    )


@pytest.fixture(autouse=True)
def dev_insecure_transport(monkeypatch):
    """Testes de RPC usam servidor local sem TLS; explícito em dev."""
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "grpc_allow_insecure", True)
    monkeypatch.setattr(settings, "grpc_insecure_port", 0)
    monkeypatch.setattr(settings, "grpc_tls_ca_cert_path", "")
    monkeypatch.setattr(settings, "grpc_tls_cert_chain_path", "")
    monkeypatch.setattr(settings, "grpc_tls_private_key_path", "")


@pytest.fixture(autouse=True)
def free_port(monkeypatch):
    """Evita bind real de portas do host nos testes de servidor."""
    monkeypatch.setattr(
        "docker_provisioner.docker_service._is_port_free",
        lambda *args, **kwargs: True,
    )


def _servicer(client: FakeDockerClient | None = None):
    fake = client or FakeDockerClient()
    return DockerProvisionerServicer(client_factory=lambda: fake), fake


def _request(app_id: str = APP_ID):
    request_cls = getattr(
        linx_docker_provisioner_pb2, "ProvisionApplicationRequest"
    )
    return request_cls(app_id=app_id)


def test_authorize_accepts_valid_bearer_token():
    authorize(FakeContext())


def test_authorize_rejects_missing_metadata():
    context = FakeContext(metadata=[])

    with pytest.raises(AbortError):
        authorize(context)

    assert context.aborted[0] == grpc.StatusCode.UNAUTHENTICATED


def test_authorize_rejects_wrong_token():
    context = FakeContext(
        metadata=[("authorization", "Bearer wrong-token-0123456789")]
    )

    with pytest.raises(AbortError):
        authorize(context)

    assert context.aborted[0] == grpc.StatusCode.UNAUTHENTICATED


def test_authorize_rejects_app_service_token():
    # Token da aplicação (injetado no container) NÃO autentica o gRPC.
    app_token = derive_app_service_token(APP_ID, APP_PEPPER)
    context = FakeContext(metadata=[("authorization", f"Bearer {app_token}")])

    with pytest.raises(AbortError):
        authorize(context)

    assert context.aborted[0] == grpc.StatusCode.UNAUTHENTICATED


def test_authorize_strips_whitespace_from_configured_token(monkeypatch):
    # Env files/docker secrets podem entregar o token com \n ou espaços;
    # o startup valida o valor stripado, então authorize deve comparar o mesmo.
    monkeypatch.setattr(
        settings,
        "provisioner_service_token",
        f"  {PROVISIONER_TOKEN}\n",
    )
    context = FakeContext(
        metadata=[("authorization", f"Bearer {PROVISIONER_TOKEN}")]
    )

    authorize(context)

    assert context.aborted is None


def test_authorize_rejects_when_token_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "provisioner_service_token", "")
    context = FakeContext()

    with pytest.raises(AbortError):
        authorize(context)

    assert context.aborted[0] == grpc.StatusCode.UNAUTHENTICATED


def test_ensure_service_token_rejects_blank_pepper(monkeypatch):
    monkeypatch.setattr(settings, "app_service_token_pepper", "   ")

    with pytest.raises(RuntimeError):
        ensure_service_token()


@pytest.mark.parametrize(
    "placeholder",
    ["changeme", "change-me-in-production"],
)
def test_ensure_service_token_rejects_pepper_placeholder(
    monkeypatch, placeholder
):
    monkeypatch.setattr(settings, "app_service_token_pepper", placeholder)

    with pytest.raises(RuntimeError):
        ensure_service_token()


def test_ensure_service_token_rejects_short_pepper(monkeypatch):
    monkeypatch.setattr(settings, "app_service_token_pepper", "short")

    with pytest.raises(RuntimeError):
        ensure_service_token()


def test_ensure_service_token_accepts_strong_token():
    ensure_service_token()


def test_ensure_provisioner_service_token_rejects_blank(monkeypatch):
    monkeypatch.setattr(settings, "provisioner_service_token", "   ")

    with pytest.raises(RuntimeError):
        ensure_service_token()


@pytest.mark.parametrize(
    "placeholder",
    ["changeme", "change-me-in-production"],
)
def test_ensure_provisioner_service_token_rejects_placeholder(
    monkeypatch, placeholder
):
    monkeypatch.setattr(settings, "provisioner_service_token", placeholder)

    with pytest.raises(RuntimeError):
        ensure_service_token()


def test_ensure_provisioner_service_token_rejects_short_token(monkeypatch):
    monkeypatch.setattr(settings, "provisioner_service_token", "short")

    with pytest.raises(RuntimeError):
        ensure_service_token()


def test_ensure_provisioner_service_token_accepts_strong_token():
    ensure_service_token()


def test_ensure_service_token_rejects_identical_tokens(monkeypatch):
    shared = "shared-token-0123456789abcdef0123456789ab"
    monkeypatch.setattr(settings, "app_service_token_pepper", shared)
    monkeypatch.setattr(settings, "provisioner_service_token", shared)

    with pytest.raises(RuntimeError, match="must be different"):
        ensure_service_token()


def test_ensure_service_token_rejects_identical_tokens_after_strip(
    monkeypatch,
):
    shared = "shared-token-0123456789abcdef0123456789ab"
    monkeypatch.setattr(settings, "app_service_token_pepper", f"  {shared}\n")
    monkeypatch.setattr(settings, "provisioner_service_token", shared)

    with pytest.raises(RuntimeError, match="must be different"):
        ensure_service_token()


def test_ensure_service_token_rejects_control_plane_token(monkeypatch):
    monkeypatch.setattr(
        settings, "app_service_token_pepper", CONTROL_PLANE_TOKEN
    )

    with pytest.raises(RuntimeError, match="control-plane"):
        ensure_service_token()


def test_provision_application_rejects_invalid_uuid():
    servicer, _ = _servicer()
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request("not-a-uuid"), context)

    assert context.aborted[0] == grpc.StatusCode.INVALID_ARGUMENT


def test_provision_application_returns_public_fields():
    servicer, client = _servicer()

    response = servicer.ProvisionApplication(_request(), FakeContext())

    assert response.container_id == "container-1"
    assert 8100 <= response.port <= 9100
    assert response.network == f"linx-app-{APP_ID}"
    assert response.image == settings.provision_image
    assert response.status == "running"
    assert response.created is True
    assert response.mqtt_topic == (f"application/{APP_ID}/device/+/event/up")
    env = client.containers.run_calls[0]["environment"]
    assert env["APP_SERVICE_TOKEN"] == derive_app_service_token(
        APP_ID, APP_PEPPER
    )
    assert env["APP_ID"] == APP_ID
    assert env["TENANT_PLAN"] == ""
    assert "SERVICE_TOKEN" not in env
    assert "db_password" not in response.DESCRIPTOR.fields_by_name
    assert client.closed is True


def test_provision_application_propagates_tenant_plan_env():
    servicer, client = _servicer()
    request = _request()
    request.tenant_plan = "pro"

    servicer.ProvisionApplication(request, FakeContext())

    env = client.containers.run_calls[0]["environment"]
    assert env["TENANT_PLAN"] == "pro"


def test_provision_application_maps_daemon_unavailable():
    client = FakeDockerClient()
    client.containers.list_error = docker.errors.DockerException("daemon down")
    servicer, _ = _servicer(client)
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request(), context)

    assert context.aborted[0] == grpc.StatusCode.UNAVAILABLE


def test_provision_application_maps_connection_error_to_unavailable():
    client = FakeDockerClient()
    client.containers.list_error = requests.exceptions.ConnectionError(
        "daemon connection reset"
    )
    servicer, _ = _servicer(client)
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request(), context)

    assert context.aborted[0] == grpc.StatusCode.UNAVAILABLE


def test_provision_application_maps_image_not_found():
    client = FakeDockerClient()
    client.containers.run_errors = [
        docker.errors.ImageNotFound("missing image")
    ]
    servicer, _ = _servicer(client)
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request(), context)

    assert context.aborted[0] == grpc.StatusCode.FAILED_PRECONDITION


def test_provision_application_maps_port_pool_exhausted(monkeypatch):
    monkeypatch.setattr(
        "docker_provisioner.docker_service._is_port_free",
        lambda *args, **kwargs: False,
    )
    servicer, _ = _servicer()
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request(), context)

    assert context.aborted[0] == grpc.StatusCode.RESOURCE_EXHAUSTED


def test_create_server_binds_configured_address(monkeypatch):
    monkeypatch.setattr(settings, "grpc_host", "127.0.0.1")
    monkeypatch.setattr(settings, "grpc_port", 0)

    server = create_server()
    try:
        assert isinstance(server, grpc.Server)
        server.start()
    finally:
        server.stop(0)


def test_create_server_raises_when_bind_fails(monkeypatch):
    fake_server = MagicMock()
    fake_server.add_insecure_port.return_value = 0
    monkeypatch.setattr(
        "docker_provisioner.server.grpc.server",
        lambda *args, **kwargs: fake_server,
    )
    monkeypatch.setattr(
        "docker_provisioner.server."
        "linx_docker_provisioner_pb2_grpc."
        "add_DockerProvisionerServicer_to_server",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(RuntimeError):
        create_server()


def test_serve_starts_and_waits_for_termination(monkeypatch):
    fake_server = MagicMock()
    monkeypatch.setattr(
        "docker_provisioner.server.create_server", lambda: fake_server
    )

    server_module.serve()

    fake_server.start.assert_called_once()
    fake_server.wait_for_termination.assert_called_once()


@pytest.fixture
def grpc_channel():
    servicer, _ = _servicer()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_docker_provisioner_pb2_grpc.add_DockerProvisionerServicer_to_server(
        servicer, server
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    channel = grpc.insecure_channel(f"127.0.0.1:{port}")
    try:
        yield channel
    finally:
        channel.close()
        server.stop(0)


def test_provision_application_over_grpc(grpc_channel):
    stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(grpc_channel)

    response = stub.ProvisionApplication(_request(), metadata=AUTH_METADATA)

    assert response.container_id == "container-1"
    assert 8100 <= response.port <= 9100
    assert response.created is True


def test_provision_application_over_grpc_requires_auth(grpc_channel):
    stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(grpc_channel)

    with pytest.raises(grpc.RpcError) as exc_info:
        stub.ProvisionApplication(_request())

    assert exc_info.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_second_provision_over_grpc_is_idempotent(grpc_channel):
    stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(grpc_channel)

    first = stub.ProvisionApplication(_request(), metadata=AUTH_METADATA)
    second = stub.ProvisionApplication(_request(), metadata=AUTH_METADATA)

    assert second.container_id == first.container_id
    assert second.port == first.port
    assert second.created is False


def _deprovision_request(app_id: str = APP_ID):
    request_cls = getattr(
        linx_docker_provisioner_pb2, "DeprovisionApplicationRequest"
    )
    return request_cls(app_id=app_id)


def _add_managed_application_resources(client: FakeDockerClient) -> None:
    from tests.fakes import FakeContainer, FakeNetwork

    client.containers.items.append(
        FakeContainer(
            "container-1",
            labels={
                "linx.managed-by": "linx-core",
                "linx.application.id": APP_ID,
            },
        )
    )
    network = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )
    client.networks.items[network.name] = network


def test_deprovision_application_returns_removed_resources():
    client = FakeDockerClient()
    _add_managed_application_resources(client)
    servicer, _ = _servicer(client)

    response = servicer.DeprovisionApplication(
        _deprovision_request(),
        FakeContext(),
    )

    assert response.network == f"linx-app-{APP_ID}"
    assert response.removed is True
    assert response.containers_removed == 1
    assert client.closed is True


def test_deprovision_application_is_idempotent():
    servicer, _ = _servicer()

    response = servicer.DeprovisionApplication(
        _deprovision_request(),
        FakeContext(),
    )

    assert response.network == f"linx-app-{APP_ID}"
    assert response.removed is False
    assert response.containers_removed == 0


def test_deprovision_application_rejects_invalid_uuid():
    servicer, _ = _servicer()
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.DeprovisionApplication(
            _deprovision_request("not-a-uuid"),
            context,
        )

    assert context.aborted[0] == grpc.StatusCode.INVALID_ARGUMENT


def test_deprovision_application_over_grpc(grpc_channel):
    stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(grpc_channel)

    response = stub.DeprovisionApplication(
        _deprovision_request(),
        metadata=AUTH_METADATA,
    )

    assert response.network == f"linx-app-{APP_ID}"
    assert response.removed is False


def test_deprovision_application_over_grpc_requires_auth(grpc_channel):
    stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(grpc_channel)

    with pytest.raises(grpc.RpcError) as exc_info:
        stub.DeprovisionApplication(_deprovision_request())

    assert exc_info.value.code() == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.parametrize(
    ("environment", "allow_insecure", "paths", "should_raise"),
    [
        ("production", False, ("", "", ""), True),
        ("production", True, ("/a", "/b", "/c"), True),
        ("production", False, ("/a", "", "/c"), True),
        ("development", False, ("", "", ""), True),
        ("development", False, ("/a", "", "/c"), True),
        ("development", False, ("/a", "/b", "/c"), False),
        ("development", True, ("", "", ""), False),
    ],
)
def test_ensure_grpc_transport_fails_closed(
    monkeypatch, environment, allow_insecure, paths, should_raise
):
    monkeypatch.setattr(settings, "environment", environment)
    monkeypatch.setattr(settings, "grpc_allow_insecure", allow_insecure)
    monkeypatch.setattr(settings, "grpc_tls_ca_cert_path", paths[0])
    monkeypatch.setattr(settings, "grpc_tls_cert_chain_path", paths[1])
    monkeypatch.setattr(settings, "grpc_tls_private_key_path", paths[2])

    if should_raise:
        with pytest.raises(RuntimeError):
            ensure_grpc_transport()
    else:
        ensure_grpc_transport()


def test_create_server_uses_secure_port_with_tls(monkeypatch, tmp_path):
    fake_server = MagicMock()
    fake_server.add_secure_port.return_value = 50052
    monkeypatch.setattr(
        "docker_provisioner.server.grpc.server",
        lambda *args, **kwargs: fake_server,
    )
    monkeypatch.setattr(
        "docker_provisioner.server._build_server_credentials",
        lambda *args: "credentials",
    )
    monkeypatch.setattr(
        "docker_provisioner.server."
        "linx_docker_provisioner_pb2_grpc."
        "add_DockerProvisionerServicer_to_server",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "grpc_allow_insecure", False)
    monkeypatch.setattr(settings, "grpc_tls_ca_cert_path", "/certs/ca.crt")
    monkeypatch.setattr(
        settings, "grpc_tls_cert_chain_path", "/certs/server.crt"
    )
    monkeypatch.setattr(
        settings, "grpc_tls_private_key_path", "/certs/server.key"
    )

    create_server()

    fake_server.add_secure_port.assert_called_once_with(
        "0.0.0.0:50052", "credentials"
    )
    fake_server.add_insecure_port.assert_not_called()


def test_create_server_binds_optional_legacy_insecure_port_in_dev(
    monkeypatch,
):
    fake_server = MagicMock()
    fake_server.add_secure_port.return_value = 50052
    fake_server.add_insecure_port.return_value = 50053
    monkeypatch.setattr(
        "docker_provisioner.server.grpc.server",
        lambda *args, **kwargs: fake_server,
    )
    monkeypatch.setattr(
        "docker_provisioner.server._build_server_credentials",
        lambda *args: "credentials",
    )
    monkeypatch.setattr(
        "docker_provisioner.server."
        "linx_docker_provisioner_pb2_grpc."
        "add_DockerProvisionerServicer_to_server",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(settings, "environment", "staging")
    monkeypatch.setattr(settings, "grpc_allow_insecure", True)
    monkeypatch.setattr(settings, "grpc_insecure_port", 50053)
    monkeypatch.setattr(settings, "grpc_tls_ca_cert_path", "/certs/ca.crt")
    monkeypatch.setattr(
        settings, "grpc_tls_cert_chain_path", "/certs/server.crt"
    )
    monkeypatch.setattr(
        settings, "grpc_tls_private_key_path", "/certs/server.key"
    )

    create_server()

    fake_server.add_secure_port.assert_called_once()
    fake_server.add_insecure_port.assert_called_once_with("0.0.0.0:50053")


def test_provision_application_rejects_legacy_container_over_grpc():
    from tests.fakes import FakeContainer

    client = FakeDockerClient()
    client.containers.items.append(
        FakeContainer(
            "legacy-container",
            labels={
                "linx.managed-by": "linx-core",
                "linx.application.id": APP_ID,
            },
            ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
            host_config={"Memory": 0},
        )
    )
    servicer, _ = _servicer(client)
    context = FakeContext()

    with pytest.raises(AbortError):
        servicer.ProvisionApplication(_request(), context)

    assert context.aborted[0] == grpc.StatusCode.FAILED_PRECONDITION
    assert client.containers.run_calls == []
    assert client.containers.items[0].removed is False


def test_settings_reject_insecure_in_production():
    from pydantic import ValidationError

    from docker_provisioner.config import DockerProvisionerSettings

    with pytest.raises(ValidationError):
        DockerProvisionerSettings(
            _env_file=None,
            environment="production",
            grpc_allow_insecure=True,
            grpc_tls_ca_cert_path="/certs/ca.crt",
            grpc_tls_cert_chain_path="/certs/server.crt",
            grpc_tls_private_key_path="/certs/server.key",
        )
