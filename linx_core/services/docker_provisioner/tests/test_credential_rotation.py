from unittest.mock import patch

import pytest

from linx_shared.app_service_token import derive_app_service_token
from linx_shared.grpc import linx_docker_provisioner_pb2
from linx_shared.security.credential_rotation import token_fingerprint

from docker_provisioner.config import settings
from docker_provisioner.docker_service import provision_application
from docker_provisioner.server import DockerProvisionerServicer
from tests.fakes import FakeContainer, FakeDockerClient, FakeNetwork

APP_ID = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
PEPPER = "test-app-pepper-0123456789abcdef"


def _patch_socket():
    return patch(
        "docker_provisioner.docker_service._is_port_free",
        lambda *args, **kwargs: True,
    )


def _provision(client, **overrides):
    params = {
        "image": "linx-tenant-app:latest",
        "port_min": 8100,
        "port_max": 9100,
        "bind_host": "0.0.0.0",
        "network_prefix": "linx-app",
        "container_port": 8000,
        "app_service_token_pepper": PEPPER,
    }
    params.update(overrides)
    with _patch_socket():
        return provision_application(client, APP_ID, **params)


def _seed_existing(client, *, env=None, labels=None):
    network = FakeNetwork(
        f"linx-app-{APP_ID}",
        labels={"linx.managed-by": "linx-core", "linx.application.id": APP_ID},
    )
    client.networks.items[network.name] = network
    container = FakeContainer(
        "existing-container",
        labels=labels
        or {
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
        },
        ports={"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8200"}]},
        environment=env or {},
        networks={network.name: {}},
        host_config={"NetworkMode": network.name},
    )
    network.connect(container)
    client.containers.items.append(container)
    return container


def test_recreate_preserves_port_db_password_tenant_plan_and_applies_env():
    client = FakeDockerClient()
    _seed_existing(
        client,
        env={
            "APP_ID": APP_ID,
            "APP_SERVICE_TOKEN": derive_app_service_token(APP_ID, PEPPER),
            "DB_PASSWORD": "keep-db-password",
            "MQTT_TOPIC": f"application/{APP_ID}/device/+/event/up",
            "TENANT_PLAN": "pro",
        },
    )
    new_token = "new-app-token-version-2"

    result = _provision(
        client,
        credential_version=2,
        app_service_token=new_token,
        rabbit_url="amqp://tenant.app.v2:pass@rabbitmq:5672/%2F",
        mqtt_username=f"linx_tenant.{APP_ID}.v2",
        mqtt_password="mqtt-pass-v2",
        previous_app_service_token="old-token-v1",
        app_service_token_grace_until="2026-12-29T00:00:00+00:00",
    )

    assert result.created is True
    assert result.port == 8200
    assert result.applied_credential_version == 2
    assert result.applied_token_fingerprint == token_fingerprint(new_token)
    assert len(client.containers.run_calls) == 1
    call = client.containers.run_calls[0]
    assert call["ports"] == {"8000/tcp": ("0.0.0.0", 8200)}
    env = call["environment"]
    assert env["DB_PASSWORD"] == "keep-db-password"
    assert env["TENANT_PLAN"] == "pro"
    assert env["APP_SERVICE_TOKEN"] == new_token
    assert env["APP_SERVICE_TOKEN_PREVIOUS"] == "old-token-v1"
    assert env["RABBIT_URL"] == "amqp://tenant.app.v2:pass@rabbitmq:5672/%2F"
    assert env["MQTT_USERNAME"] == f"linx_tenant.{APP_ID}.v2"
    assert env["MQTT_PASSWORD"] == "mqtt-pass-v2"
    assert call["labels"]["linx.credential_version"] == "2"


def test_same_version_and_env_reuses_container_without_recreate():
    client = FakeDockerClient()
    new_token = "new-app-token-version-2"
    _seed_existing(
        client,
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
            "linx.credential_version": "2",
        },
        env={
            "APP_ID": APP_ID,
            "APP_SERVICE_TOKEN": new_token,
            "DB_PASSWORD": "keep-db-password",
            "MQTT_TOPIC": f"application/{APP_ID}/device/+/event/up",
            "TENANT_PLAN": "pro",
            "RABBIT_URL": "amqp://tenant.app.v2:pass@rabbitmq:5672/%2F",
            "MQTT_USERNAME": f"linx_tenant.{APP_ID}.v2",
            "MQTT_PASSWORD": "mqtt-pass-v2",
        },
    )

    result = _provision(
        client,
        credential_version=2,
        app_service_token=new_token,
        rabbit_url="amqp://tenant.app.v2:pass@rabbitmq:5672/%2F",
        mqtt_username=f"linx_tenant.{APP_ID}.v2",
        mqtt_password="mqtt-pass-v2",
    )

    assert result.created is False
    assert result.applied_credential_version == 2
    assert client.containers.run_calls == []


def test_purge_removes_previous_token_env_by_recreating_same_version():
    client = FakeDockerClient()
    new_token = "new-app-token-version-2"
    _seed_existing(
        client,
        labels={
            "linx.managed-by": "linx-core",
            "linx.application.id": APP_ID,
            "linx.credential_version": "2",
        },
        env={
            "APP_ID": APP_ID,
            "APP_SERVICE_TOKEN": new_token,
            "DB_PASSWORD": "keep-db-password",
            "MQTT_TOPIC": f"application/{APP_ID}/device/+/event/up",
            "TENANT_PLAN": "pro",
            "APP_SERVICE_TOKEN_PREVIOUS": "old-token-v1",
            "APP_SERVICE_TOKEN_GRACE_UNTIL": "2026-12-29T00:00:00+00:00",
        },
    )

    result = _provision(
        client,
        credential_version=2,
        app_service_token=new_token,
    )

    assert result.created is True
    env = client.containers.run_calls[0]["environment"]
    assert "APP_SERVICE_TOKEN_PREVIOUS" not in env
    assert "APP_SERVICE_TOKEN_GRACE_UNTIL" not in env
    assert env["DB_PASSWORD"] == "keep-db-password"


def test_legacy_without_version_keeps_reusing_existing_container():
    client = FakeDockerClient()
    _seed_existing(client, env={})

    result = _provision(client)

    assert result.created is False
    assert result.applied_credential_version == 1
    assert client.containers.run_calls == []


class _FakeContext:
    def __init__(self):
        self._metadata = [
            ("authorization", f"Bearer {settings.provisioner_service_token}")
        ]

    def abort(self, code, details):
        raise RuntimeError(details)

    def invocation_metadata(self):
        return self._metadata


def test_server_forwards_explicit_credentials_and_confirms_applied_version():
    fake = FakeDockerClient()
    servicer = DockerProvisionerServicer(client_factory=lambda: fake)
    request = linx_docker_provisioner_pb2.ProvisionApplicationRequest(
        app_id=APP_ID,
        tenant_plan="pro",
        credential_version=2,
        app_service_token="explicit-token-v2",
        rabbit_url="amqp://tenant.app.v2:p@rabbitmq:5672/%2F",
        mqtt_username=f"linx_tenant.{APP_ID}.v2",
        mqtt_password="mqtt-v2",
    )

    response = servicer.ProvisionApplication(request, _FakeContext())

    assert response.applied_credential_version == 2
    assert response.applied_token_fingerprint == token_fingerprint(
        "explicit-token-v2"
    )
    env = fake.containers.run_calls[0]["environment"]
    assert env["APP_SERVICE_TOKEN"] == "explicit-token-v2"
    assert env["RABBIT_URL"] == "amqp://tenant.app.v2:p@rabbitmq:5672/%2F"
    assert env["MQTT_USERNAME"] == f"linx_tenant.{APP_ID}.v2"
    assert env["MQTT_PASSWORD"] == "mqtt-v2"
    assert env["TENANT_PLAN"] == "pro"


def test_provisioner_settings_invalid_keyring_does_not_leak_secret(
    monkeypatch, caplog
):
    import logging

    from docker_provisioner.config import DockerProvisionerSettings
    from pydantic import ValidationError

    secret = "super-secret-keyring-startup-0123456789"
    monkeypatch.setenv(
        "APP_SERVICE_TOKEN_SECRETS", f"invalid-entry-{secret}"
    )
    with pytest.raises(ValidationError) as exc_info:
        DockerProvisionerSettings(_env_file=None)
    error = exc_info.value
    assert secret not in str(error)
    assert secret not in repr(error)
    logging.getLogger("docker_provisioner.config").exception(
        "startup configuration failed"
    )
    assert secret not in caplog.text
