import random
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import docker
import grpc
import pytest
from linx_shared.app_service_token import derive_app_service_token

from docker_provisioner.docker_service import (
    PortPoolExhausted,
    ProvisioningError,
    allocate_port,
    deprovision_application,
    provision_application,
)
from tests.fakes import FakeContainer, FakeDockerClient, FakeNetwork

APP_ID = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
OTHER_APP_ID = "8a2b4c6d-1e3f-4a5b-8c7d-9e0f1a2b3c4d"
APP_PEPPER = "test-app-pepper-0123456789abcdef"


class FakeSocket:
    """Socket que falha no bind quando a porta está ocupada no host."""

    def __init__(self, used_ports: set[int]) -> None:
        self.used_ports = used_ports

    def bind(self, address: tuple[str, int]) -> None:
        if address[1] in self.used_ports:
            raise OSError("address already in use")

    def close(self) -> None:
        return None


def _patch_socket(used_ports: set[int] | None = None):
    used = used_ports or set()
    return patch(
        "docker_provisioner.docker_service.socket.socket",
        side_effect=lambda *args, **kwargs: FakeSocket(used),
    )


def _add_published_port(
    client: FakeDockerClient, port: int, *, status: str = "running"
) -> FakeContainer:
    container = FakeContainer(
        f"existing-{port}",
        status=status,
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(port)}]},
    )
    client.containers.items.append(container)
    return container


def _provision(client: FakeDockerClient, *, app_id: str = APP_ID, **overrides):
    params: dict[str, Any] = {
        "image": "linx-tenant-app:latest",
        "port_min": 8100,
        "port_max": 9100,
        "bind_host": "0.0.0.0",
        "network_prefix": "linx-app",
        "container_port": 8000,
        "app_service_token_pepper": APP_PEPPER,
    }
    params.update(overrides)
    return provision_application(client, app_id, **params)


def test_allocate_port_returns_port_in_range():
    client = FakeDockerClient()

    with _patch_socket():
        port = allocate_port(
            client, 8100, 9100, "0.0.0.0", rng=random.Random(1)
        )

    assert 8100 <= port <= 9100


def test_allocate_port_skips_docker_published_ports():
    client = FakeDockerClient()
    _add_published_port(client, 8100)

    with _patch_socket():
        port = allocate_port(
            client, 8100, 9100, "0.0.0.0", rng=random.Random(1)
        )

    assert port != 8100
    assert 8100 <= port <= 9100


def test_allocate_port_skips_host_bound_ports():
    client = FakeDockerClient()

    with _patch_socket({8100}):
        port = allocate_port(
            client, 8100, 9100, "0.0.0.0", rng=random.Random(1)
        )

    assert port != 8100


def test_allocate_port_raises_resource_exhausted():
    client = FakeDockerClient()

    with _patch_socket({8100, 8101}):
        with pytest.raises(ProvisioningError) as exc_info:
            allocate_port(client, 8100, 8101, "0.0.0.0", rng=random.Random(1))

    assert isinstance(exc_info.value, PortPoolExhausted)
    assert exc_info.value.status == grpc.StatusCode.RESOURCE_EXHAUSTED


def test_provision_creates_network_and_container_with_env_and_labels():
    client = FakeDockerClient()
    container_port = 8000

    with _patch_socket():
        result = _provision(client)

    assert result.created is True
    assert result.container_id == "container-1"
    assert result.image == "linx-tenant-app:latest"
    assert result.network == f"linx-app-{APP_ID}"
    assert result.status == "running"
    assert result.mqtt_topic == f"application/{APP_ID}/device/+/event/up"
    assert 8100 <= result.port <= 9100

    assert len(client.networks.create_calls) == 1
    assert client.networks.create_calls[0]["name"] == f"linx-app-{APP_ID}"
    assert client.networks.create_calls[0]["driver"] == "bridge"
    assert client.networks.create_calls[0]["internal"] is True
    assert (
        client.networks.items[f"linx-app-{APP_ID}"].attrs["Internal"] is True
    )

    assert len(client.containers.run_calls) == 1
    call = client.containers.run_calls[0]
    assert call["image"] == "linx-tenant-app:latest"
    assert call["name"] == f"linx-app-{APP_ID}"
    assert call["detach"] is True
    assert call["network"] == f"linx-app-{APP_ID}"
    assert call["ports"] == {f"{container_port}/tcp": ("0.0.0.0", result.port)}
    assert call["labels"] == {
        "linx.managed-by": "linx-core",
        "linx.application.id": APP_ID,
    }
    assert call["restart_policy"] == {"Name": "unless-stopped"}
    assert call["security_opt"] == ["no-new-privileges:true"]
    assert call["privileged"] is False
    assert call["user"] == "1000:1000"
    assert call["read_only"] is True
    assert call["cap_drop"] == ["ALL"]
    assert call["mem_limit"] == "256m"
    assert call["nano_cpus"] == 250_000_000
    assert call["pids_limit"] == 128
    assert call["tmpfs"] == {"/tmp": "size=16m,noexec,nosuid,nodev"}
    assert call["environment"]["APP_ID"] == APP_ID
    assert call["environment"]["APP_SERVICE_TOKEN"] == (
        derive_app_service_token(APP_ID, APP_PEPPER)
    )
    assert call["environment"]["MQTT_TOPIC"] == (
        f"application/{APP_ID}/device/+/event/up"
    )
    assert call["environment"]["DB_PASSWORD"]
    assert set(call["environment"]) == {
        "APP_ID",
        "DB_PASSWORD",
        "MQTT_TOPIC",
        "APP_SERVICE_TOKEN",
        "TENANT_PLAN",
    }
    assert call["environment"]["TENANT_PLAN"] == ""
    assert "SERVICE_TOKEN" not in call["environment"]
    assert "PROVISIONER_SERVICE_TOKEN" not in call["environment"]
    assert "db_password" not in result.__dict__


def test_provision_injects_whitelisted_tenant_plan_env():
    client = FakeDockerClient()

    with _patch_socket():
        _provision(client, tenant_plan="standard")

    env = client.containers.run_calls[0]["environment"]
    assert env["TENANT_PLAN"] == "standard"


def test_provision_derives_distinct_tokens_per_application():
    client = FakeDockerClient()

    with _patch_socket():
        _provision(client)
        _provision(client, app_id=OTHER_APP_ID)

    token_a = client.containers.run_calls[0]["environment"][
        "APP_SERVICE_TOKEN"
    ]
    token_b = client.containers.run_calls[1]["environment"][
        "APP_SERVICE_TOKEN"
    ]

    assert token_a == derive_app_service_token(APP_ID, APP_PEPPER)
    assert token_b == derive_app_service_token(OTHER_APP_ID, APP_PEPPER)
    assert token_a != token_b


def test_provision_reuses_existing_network():
    client = FakeDockerClient()
    client.networks.items[f"linx-app-{APP_ID}"] = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )

    with _patch_socket():
        _provision(client)

    assert client.networks.create_calls == []
    assert len(client.containers.run_calls) == 1


def _add_internal_network(client: FakeDockerClient) -> FakeNetwork:
    name = f"linx-app-{APP_ID}"
    network = FakeNetwork(name, labels={"linx.managed-by": "linx-core"})
    client.networks.items[name] = network
    return network


def test_provision_is_idempotent_for_existing_container():
    client = FakeDockerClient()
    _add_internal_network(client)
    existing = FakeContainer(
        "existing-container",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}},
        host_config={"NetworkMode": f"linx-app-{APP_ID}"},
    )
    client.containers.items.append(existing)

    result = _provision(client)

    assert result.created is False
    assert result.container_id == "existing-container"
    assert result.port == 8200
    assert result.status == "running"
    assert client.containers.run_calls == []


def test_provision_reports_actual_image_and_network_of_existing_container():
    client = FakeDockerClient()
    _add_internal_network(client)
    existing = FakeContainer(
        "existing-container",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}},
        host_config={"NetworkMode": f"linx-app-{APP_ID}"},
    )
    existing.attrs["Config"]["Image"] = "actual-image:1.2.3"
    client.containers.items.append(existing)

    result = _provision(client)

    assert result.image == "actual-image:1.2.3"
    assert result.network == f"linx-app-{APP_ID}"


def test_provision_starts_stopped_container():
    client = FakeDockerClient()
    _add_internal_network(client)
    existing = FakeContainer(
        "stopped-container",
        status="exited",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}},
        host_config={"NetworkMode": f"linx-app-{APP_ID}"},
    )
    client.containers.items.append(existing)

    result = _provision(client)

    assert existing.started is True
    assert result.created is False
    assert result.status == "running"


def test_provision_rejects_multiple_containers():
    client = FakeDockerClient()
    for index in range(2):
        client.containers.items.append(
            FakeContainer(
                f"duplicate-{index}",
                labels={
                    "linx.managed-by": "linx-core",
                    "linx.application.id": APP_ID,
                },
                ports={
                    "8000/tcp": [
                        {"HostIp": "0.0.0.0", "HostPort": str(8200 + index)}
                    ]
                },
            )
        )

    with pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.ABORTED


def test_provision_image_not_found_maps_failed_precondition():
    client = FakeDockerClient()
    client.containers.run_errors = [
        docker.errors.ImageNotFound("image not found")
    ]

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION


def test_provision_daemon_unavailable_maps_unavailable():
    client = FakeDockerClient()
    client.containers.list_error = docker.errors.DockerException(
        "daemon unavailable"
    )

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.UNAVAILABLE


def test_provision_api_error_maps_internal():
    client = FakeDockerClient()
    client.containers.run_errors = [docker.errors.APIError("boom")]

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.INTERNAL


@pytest.mark.parametrize(
    "labels",
    [
        pytest.param({"linx.application.id": APP_ID}, id="sem-managed-by"),
        pytest.param(
            {
                "linx.application.id": APP_ID,
                "linx.managed-by": "outro-provisioner",
            },
            id="managed-by-divergente",
        ),
    ],
)
@pytest.mark.parametrize("name", [f"linx-app-{APP_ID}", "manual-container"])
def test_provision_rejects_unmanaged_container_for_same_app(
    labels: dict[str, str],
    name: str,
):
    client = FakeDockerClient()
    foreign = FakeContainer(
        "manual-container",
        name=name,
        labels=labels,
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
    )
    client.containers.items.append(foreign)

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert foreign.id in exc_info.value.message
    assert name in exc_info.value.message
    assert client.containers.run_calls == []
    assert len(client.containers.items) == 1


def test_provision_name_conflict_maps_failed_precondition():
    client = FakeDockerClient()
    # Sem label de aplicação, o container escapa do check de ownership, mas o
    # nome derivado do app colide no `run`.
    conflicting = FakeContainer(
        "manual-container",
        name=f"linx-app-{APP_ID}",
        labels={},
    )
    client.containers.items.append(conflicting)

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert f"linx-app-{APP_ID}" in exc_info.value.message
    assert len(client.containers.items) == 1


def test_provision_retries_on_port_collision():
    client = FakeDockerClient()
    client.containers.run_errors = [
        docker.errors.APIError("409 port is already allocated")
    ]

    with _patch_socket():
        result = _provision(client)

    assert result.created is True
    assert len(client.containers.run_calls) == 2
    first_port = client.containers.run_calls[0]["ports"]["8000/tcp"][1]
    second_port = client.containers.run_calls[1]["ports"]["8000/tcp"][1]
    assert first_port != second_port


def test_provision_uses_uuid_app_id_from_request():
    client = FakeDockerClient()
    app_id = str(uuid4())

    with _patch_socket():
        result = _provision(client, app_id=app_id)

    assert result.mqtt_topic == f"application/{app_id}/device/+/event/up"


def test_provision_serializes_concurrent_calls_for_same_app():
    client = FakeDockerClient()
    client.containers.run_delay = 0.05

    with _patch_socket(), ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _provision(client), range(2)))

    assert len(client.containers.items) == 1
    assert sorted(result.created for result in results) == [False, True]
    assert len({result.container_id for result in results}) == 1


def _deprovision(client: FakeDockerClient, *, app_id: str = APP_ID):
    return deprovision_application(
        client,
        app_id,
        network_prefix="linx-app",
    )


def test_provision_creates_distinct_bridge_networks_per_app():
    client = FakeDockerClient()

    with _patch_socket():
        first = _provision(client, app_id=APP_ID)
        second = _provision(client, app_id=OTHER_APP_ID)

    assert first.network == f"linx-app-{APP_ID}"
    assert second.network == f"linx-app-{OTHER_APP_ID}"
    assert first.network != second.network
    assert [call["driver"] for call in client.networks.create_calls] == [
        "bridge",
        "bridge",
    ]
    assert [call["name"] for call in client.networks.create_calls] == [
        first.network,
        second.network,
    ]
    assert client.containers.run_calls[0]["network"] == first.network
    assert client.containers.run_calls[1]["network"] == second.network


def test_deprovision_removes_application_container_and_network():
    client = FakeDockerClient()
    with _patch_socket():
        _provision(client)
    network = client.networks.items[f"linx-app-{APP_ID}"]

    result = _deprovision(client)

    assert result.removed is True
    assert result.network == f"linx-app-{APP_ID}"
    assert result.containers_removed == 1
    assert client.containers.items[0].removed is True
    assert network.removed is True


def test_deprovision_is_idempotent_when_resources_are_missing():
    client = FakeDockerClient()

    result = _deprovision(client)

    assert result.removed is False
    assert result.network == f"linx-app-{APP_ID}"
    assert result.containers_removed == 0


def test_deprovision_does_not_touch_another_application_network():
    client = FakeDockerClient()
    with _patch_socket():
        _provision(client, app_id=APP_ID)
        _provision(client, app_id=OTHER_APP_ID)

    _deprovision(client, app_id=APP_ID)

    assert client.networks.items[f"linx-app-{APP_ID}"].removed is True
    assert client.networks.items[f"linx-app-{OTHER_APP_ID}"].removed is False
    assert client.containers.items[1].removed is False


def test_deprovision_refuses_network_labeled_for_another_application():
    client = FakeDockerClient()
    network = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": OTHER_APP_ID,
        },
    )
    client.networks.items[network.name] = network

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert network.removed is False


def test_deprovision_refuses_network_with_attached_containers():
    client = FakeDockerClient()
    network = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )
    network.attrs["Containers"] = {"foreign-container": {}}
    client.networks.items[network.name] = network

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert network.removed is False


def test_deprovision_ignores_container_without_managed_label():
    client = FakeDockerClient()
    foreign = FakeContainer(
        "manual-container",
        labels={"linx.application.id": APP_ID},
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
    )
    client.containers.items.append(foreign)
    network = client.networks.create(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )

    result = _deprovision(client)

    assert result.containers_removed == 0
    assert foreign.removed is False
    assert network.removed is True


def test_deprovision_detaches_containers_before_removing_network():
    client = FakeDockerClient()
    with _patch_socket():
        _provision(client)
    network = client.networks.items[f"linx-app-{APP_ID}"]
    assert network.attrs["Containers"], "provisioning deve anexar o container"

    result = _deprovision(client)

    assert network.attrs["Containers"] == {}
    assert network.removed is True
    assert result.containers_removed == 1


def test_deprovision_network_get_docker_error_maps_unavailable():
    client = FakeDockerClient()
    client.networks.get_error = docker.errors.DockerException("daemon down")

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.UNAVAILABLE


def test_deprovision_network_remove_docker_error_maps_internal():
    client = FakeDockerClient()
    network = client.networks.create(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )
    network.remove_error = docker.errors.APIError("cannot remove network")

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.INTERNAL
    assert network.removed is False


def test_deprovision_container_remove_error_maps_internal():
    client = FakeDockerClient()
    container = FakeContainer(
        "managed-container",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )
    container.remove_error = docker.errors.APIError("cannot remove container")
    client.containers.items.append(container)

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.INTERNAL
    assert container.removed is False


def test_deprovision_network_remove_not_found_is_idempotent():
    client = FakeDockerClient()
    network = client.networks.create(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
    )
    network.remove_error = docker.errors.NotFound("network already gone")

    result = _deprovision(client)

    assert result.removed is False
    assert result.containers_removed == 0
    assert network.removed is False


def test_deprovision_removes_legacy_unlabeled_network_when_empty():
    client = FakeDockerClient()
    network = FakeNetwork(f"linx-app-{APP_ID}")
    client.networks.items[network.name] = network

    result = _deprovision(client)

    assert result.removed is True
    assert network.removed is True


def test_deprovision_preserves_legacy_unlabeled_network_with_containers():
    client = FakeDockerClient()
    network = FakeNetwork(f"linx-app-{APP_ID}")
    network.attrs["Containers"] = {"foreign-container": {}}
    client.networks.items[network.name] = network

    with pytest.raises(ProvisioningError) as exc_info:
        _deprovision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert network.removed is False


@pytest.mark.parametrize(
    "host_config",
    [
        {
            "Privileged": True,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 250_000_000,
            "PidsLimit": 128,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 0,
            "NanoCpus": 250_000_000,
            "PidsLimit": 128,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 0,
            "PidsLimit": 128,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 250_000_000,
            "PidsLimit": None,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 250_000_000,
            "PidsLimit": 128,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": [],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 250_000_000,
            "PidsLimit": 128,
        },
        {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": [],
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 250_000_000,
            "PidsLimit": 128,
        },
    ],
)
def test_provision_rejects_legacy_managed_container_without_limits(
    host_config,
):
    client = FakeDockerClient()
    legacy = FakeContainer(
        "legacy-container",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        host_config=host_config,
    )
    client.containers.items.append(legacy)

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert "DeprovisionApplication" in exc_info.value.message
    assert legacy.removed is False
    assert len(client.containers.items) == 1
    assert client.containers.run_calls == []


def test_legacy_container_requires_explicit_deprovision_then_reprovision():
    client = FakeDockerClient()
    legacy = FakeContainer(
        "legacy-container",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        host_config={"Privileged": True, "Memory": 0, "PidsLimit": None},
    )
    client.containers.items.append(legacy)

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert legacy.removed is False

    result = _deprovision(client)
    assert result.removed is True
    assert legacy.removed is True

    with _patch_socket():
        reprovisioned = _provision(client)

    assert reprovisioned.created is True
    call = client.containers.run_calls[-1]
    assert call["read_only"] is True
    assert call["cap_drop"] == ["ALL"]
    assert call["mem_limit"] == "256m"


def test_provision_rejects_root_user_legacy_container():
    client = FakeDockerClient()
    _add_internal_network(client)
    legacy = FakeContainer(
        "legacy-root",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}},
        host_config={"NetworkMode": f"linx-app-{APP_ID}"},
        user="0:0",
    )
    client.containers.items.append(legacy)

    with pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert "user não-root" in exc_info.value.message
    assert legacy.removed is False


def test_provision_rejects_tmpfs_without_hardening_options():
    client = FakeDockerClient()
    _add_internal_network(client)
    legacy = FakeContainer(
        "legacy-tmpfs",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}},
        host_config={
            "NetworkMode": f"linx-app-{APP_ID}",
            "Tmpfs": {"/tmp": "size=16m"},
        },
    )
    client.containers.items.append(legacy)

    with pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION


def test_provision_rejects_container_attached_to_external_bridge():
    client = FakeDockerClient()
    _add_internal_network(client)
    legacy = FakeContainer(
        "legacy-network",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        networks={f"linx-app-{APP_ID}": {}, "bridge": {}},
        host_config={"NetworkMode": f"linx-app-{APP_ID}"},
    )
    client.containers.items.append(legacy)

    with pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION


def test_provision_rejects_existing_network_not_internal():
    client = FakeDockerClient()
    network = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        internal=False,
    )
    client.networks.items[network.name] = network

    with _patch_socket(), pytest.raises(ProvisioningError) as exc_info:
        _provision(client)

    assert exc_info.value.status == grpc.StatusCode.FAILED_PRECONDITION
    assert client.containers.run_calls == []


def test_provision_connects_explicit_egress_network():
    client = FakeDockerClient()
    egress = FakeNetwork("linx-egress", internal=False)
    client.networks.items[egress.name] = egress

    with _patch_socket():
        result = _provision(client, egress_network="linx-egress")

    assert result.created is True
    container = client.containers.items[0]
    assert set(container.attrs["NetworkSettings"]["Networks"]) == {
        f"linx-app-{APP_ID}",
        "linx-egress",
    }
    assert container.id in egress.attrs["Containers"]


def test_settings_reject_root_user():
    from pydantic import ValidationError

    from docker_provisioner.config import DockerProvisionerSettings

    with pytest.raises(ValidationError):
        DockerProvisionerSettings(_env_file=None, provision_user="0:0")
    with pytest.raises(ValidationError):
        DockerProvisionerSettings(_env_file=None, provision_user="root")
