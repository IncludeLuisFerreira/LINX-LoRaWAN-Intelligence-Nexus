import json
import sys
import types
from typing import Any

import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import (
    mqtt_tenant_publish_topic,
    mqtt_tenant_role,
    mqtt_tenant_subscribe_topic,
    mqtt_tenant_user,
)

from control_api.mqtt_admin import MqttAdminClient


def _client(executor=None, **kwargs):
    return MqttAdminClient(
        "mosquitto",
        8883,
        "admin",
        "secret",
        executor=executor,
        **kwargs,
    )


def _commands(executor):
    captured: list[list[dict]] = []

    def run(commands):
        captured.append(commands)
        return executor(commands)

    return captured, run


def test_provision_tenant_builds_convergent_role_and_client_commands():
    captured: list[list[dict]] = []

    def executor(commands):
        captured.append(commands)
        return [{} for _ in commands]

    _client(executor).provision_tenant("app-1", "derived-pass")

    commands = captured[0]
    role = mqtt_tenant_role("app-1")
    user = mqtt_tenant_user("app-1")
    assert commands[0] == {"command": "deleteClient", "username": user}
    assert commands[1] == {"command": "deleteRole", "rolename": role}
    assert commands[2] == {"command": "createRole", "rolename": role}
    acls = [c for c in commands if c["command"] == "addRoleACL"]
    assert acls == [
        {
            "command": "addRoleACL",
            "rolename": role,
            "acltype": "subscribePattern",
            "topic": mqtt_tenant_subscribe_topic("app-1"),
            "allow": True,
            "priority": 1,
        },
        {
            "command": "addRoleACL",
            "rolename": role,
            "acltype": "publishClientSend",
            "topic": mqtt_tenant_publish_topic("app-1"),
            "allow": True,
            "priority": 1,
        },
        {
            "command": "addRoleACL",
            "rolename": role,
            "acltype": "publishClientReceive",
            "topic": mqtt_tenant_subscribe_topic("app-1"),
            "allow": True,
            "priority": 1,
        },
    ]
    assert commands[-1] == {
        "command": "createClient",
        "username": user,
        "password": "derived-pass",
        "roles": [{"rolename": role}],
    }


def test_delete_tenant_builds_client_and_role_commands():
    captured, executor = _commands(lambda commands: [{} for _ in commands])

    _client(executor).delete_tenant("app-1")

    assert captured[0] == [
        {"command": "deleteClient", "username": mqtt_tenant_user("app-1")},
        {"command": "deleteRole", "rolename": mqtt_tenant_role("app-1")},
    ]


def test_duplicate_and_not_found_errors_are_ignored_for_idempotency():
    def executor(commands):
        return [{"error": "Role already exists"} for _ in commands]

    _client(executor).provision_tenant("app-1", "pass")

    def missing(commands):
        return [{"error": "Client does not exist"} for _ in commands]

    _client(missing).delete_tenant("app-1")


def test_delete_tenant_ignores_missing_client_or_role_independently():
    def missing_client(commands):
        return [{"error": "Client does not exist"}, {}]

    _client(missing_client).delete_tenant("app-1")

    def missing_role(commands):
        return [{}, {"error": "Role does not exist"}]

    _client(missing_role).delete_tenant("app-1")


def test_create_client_duplicate_is_ignored():
    def executor(commands):
        return [
            (
                {}
                if command["command"] != "createClient"
                else {"error": "Client already exists"}
            )
            for command in commands
        ]

    _client(executor).provision_tenant("app-1", "pass")


def test_other_errors_raise_external_service_error():
    def executor(commands):
        return [{} for _ in commands[:-1]] + [
            {"command": "createClient", "error": "Not authorized"}
        ]

    with pytest.raises(ExternalServiceError) as exc_info:
        _client(executor).provision_tenant("app-1", "pass")

    assert exc_info.value.service == "mosquitto"
    assert "createClient" in exc_info.value.message


def test_generic_executor_exception_is_normalized():
    def executor(commands):
        raise RuntimeError("boom")

    with pytest.raises(ExternalServiceError) as exc_info:
        _client(executor).provision_tenant("app-1", "pass")

    assert exc_info.value.operation == "provision_tenant"
    assert "boom" in exc_info.value.message


def test_response_count_mismatch_raises_external_service_error():
    def executor(commands):
        return [{}]

    with pytest.raises(ExternalServiceError) as exc_info:
        _client(executor).provision_tenant("app-1", "pass")

    assert "responses for" in exc_info.value.message


class _ReasonCode:
    def __init__(self, value: int = 0) -> None:
        self.value = value
        self.is_failure = value != 0

    def __str__(self) -> str:
        return "Not authorized" if self.value == 135 else "Success"


class _Message:
    def __init__(self, payload: str | bytes) -> None:
        self.payload = payload


class FakePahoClient:
    mode = "success"
    instances: list["FakePahoClient"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.on_connect: Any = None
        self.on_disconnect: Any = None
        self.on_message: Any = None
        self.tls_ca_certs = "unset"
        self.published: list[tuple[str, str]] = []
        FakePahoClient.instances.append(self)

    def username_pw_set(self, username, password) -> None:
        self.username = username
        self.password = password

    def tls_set(self, ca_certs=None) -> None:
        self.tls_ca_certs = ca_certs

    def connect_async(self, host, port, keepalive=60) -> None:
        self.target = (host, port, keepalive)

    def loop_start(self) -> None:
        if self.mode == "timeout":
            return
        if self.mode == "auth":
            self.on_connect(self, None, {}, _ReasonCode(135), properties=None)
            return
        self.on_connect(self, None, {}, _ReasonCode(0), properties=None)

    def subscribe(self, topic, qos=0) -> None:
        self.subscribed = (topic, qos)

    def publish(self, topic, payload, qos=0) -> None:
        self.published.append((topic, payload))
        if self.mode != "success":
            return
        data = json.loads(payload)
        # Responde fora de ordem para exercitar a correlacao.
        responses = [
            {
                **command,
                "correlationData": command["correlationData"],
            }
            for command in reversed(data["commands"])
        ]
        self.on_message(
            self, None, _Message(json.dumps({"responses": responses}))
        )

    def loop_stop(self) -> None:
        return None

    def disconnect(self) -> None:
        if self.on_disconnect is not None:
            self.on_disconnect(self, None, {}, _ReasonCode(0), properties=None)


@pytest.fixture
def fake_paho(monkeypatch):
    paho = types.ModuleType("paho")
    mqtt_module = types.ModuleType("paho.mqtt")
    client_module = types.ModuleType("paho.mqtt.client")

    class CallbackAPIVersion:
        VERSION2 = 2

    client_module.Client = FakePahoClient
    client_module.CallbackAPIVersion = CallbackAPIVersion
    mqtt_module.client = client_module
    paho.mqtt = mqtt_module
    monkeypatch.setitem(sys.modules, "paho", paho)
    monkeypatch.setitem(sys.modules, "paho.mqtt", mqtt_module)
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", client_module)
    FakePahoClient.mode = "success"
    FakePahoClient.instances.clear()
    return FakePahoClient


def _provision_commands():
    return [
        {"command": "deleteClient", "username": "user"},
        {"command": "createClient", "username": "user"},
    ]


def test_paho_execute_success_maps_responses_by_correlation(fake_paho):
    client = _client(timeout=1.0, ca_cert="", use_tls=True)

    responses = client._paho_execute(_provision_commands())

    assert [r["command"] for r in responses] == [
        "deleteClient",
        "createClient",
    ]
    fake = fake_paho.instances[-1]
    assert fake.target[0] == "mosquitto"
    assert fake.subscribed[0] == "$CONTROL/dynamic-security/v1/response"
    assert fake.tls_ca_certs is None


def test_paho_execute_timeout_raises(fake_paho):
    fake_paho.mode = "timeout"
    client = _client(timeout=0.01)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.provision_tenant("app-1", "pass")

    assert "timeout" in exc_info.value.message


def test_paho_execute_auth_failure_raises_clear_error(fake_paho):
    fake_paho.mode = "auth"
    client = _client(timeout=1.0)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.provision_tenant("app-1", "pass")

    assert "connection rejected" in exc_info.value.message


# --- Configuração / dependência ------------------------------------------


def test_mosquitto_admin_ca_cert_empty_normalizes_to_none():
    from control_api.config import ControleSettings

    empty = ControleSettings(mosquitto_admin_ca_cert="")
    blank = ControleSettings(mosquitto_admin_ca_cert="   ")
    path = ControleSettings(mosquitto_admin_ca_cert="/mosquitto/certs/ca.crt")

    assert empty.mosquitto_admin_ca_cert is None
    assert blank.mosquitto_admin_ca_cert is None
    assert path.mosquitto_admin_ca_cert == "/mosquitto/certs/ca.crt"


def test_mosquitto_admin_empty_host_needs_no_secrets():
    from control_api.config import ControleSettings

    settings = ControleSettings(mosquitto_admin_host="")
    assert settings.mosquitto_admin_password == ""
    assert settings.mosquitto_tenant_secret == ""


def test_mosquitto_admin_requires_long_secrets():
    from pydantic import ValidationError

    from control_api.config import ControleSettings

    with pytest.raises(ValidationError, match="MOSQUITTO_ADMIN_PASSWORD"):
        ControleSettings(
            mosquitto_admin_host="mosquitto",
            mosquitto_admin_password="short",
            mosquitto_tenant_secret="x" * 16,
        )
    with pytest.raises(ValidationError, match="MOSQUITTO_TENANT_SECRET"):
        ControleSettings(
            mosquitto_admin_host="mosquitto",
            mosquitto_admin_password="x" * 16,
            mosquitto_tenant_secret="short",
        )


def test_mosquitto_admin_rejects_known_placeholder():
    from pydantic import ValidationError

    from control_api.config import ControleSettings

    with pytest.raises(ValidationError, match="placeholder"):
        ControleSettings(
            mosquitto_admin_host="mosquitto",
            mosquitto_admin_password="linx-admin-dev-change-me",
            mosquitto_tenant_secret="x" * 16,
        )


def test_mosquitto_admin_accepts_valid_secrets():
    from control_api.config import ControleSettings

    settings = ControleSettings(
        mosquitto_admin_host="mosquitto",
        mosquitto_admin_password="a" * 16,
        mosquitto_tenant_secret="b" * 16,
    )
    assert settings.mosquitto_admin_password == "a" * 16
    assert settings.mosquitto_tenant_secret == "b" * 16


def test_get_mqtt_admin_client_none_without_host(monkeypatch):
    from control_api import dependencies

    monkeypatch.setattr(dependencies.settings, "mosquitto_admin_host", "")
    dependencies._build_mqtt_admin_client.cache_clear()
    try:
        assert dependencies.get_mqtt_admin_client() is None
    finally:
        dependencies._build_mqtt_admin_client.cache_clear()


def test_get_mqtt_admin_client_builds_with_host(monkeypatch):
    from control_api import dependencies

    monkeypatch.setattr(
        dependencies.settings, "mosquitto_admin_host", "mosquitto"
    )
    monkeypatch.setattr(
        dependencies.settings, "mosquitto_admin_password", "a" * 16
    )
    monkeypatch.setattr(
        dependencies.settings, "mosquitto_tenant_secret", "b" * 16
    )
    monkeypatch.setattr(dependencies.settings, "mosquitto_admin_ca_cert", None)
    dependencies._build_mqtt_admin_client.cache_clear()
    try:
        client = dependencies.get_mqtt_admin_client()
    finally:
        dependencies._build_mqtt_admin_client.cache_clear()

    assert isinstance(client, MqttAdminClient)
    assert client._ca_cert is None


def test_provision_tenant_version_creates_specific_version_without_deleting_others():
    captured, executor = _commands(lambda commands: [{} for _ in commands])

    _client(executor).provision_tenant_version("app-1", 2, "pass-v2")

    commands = captured[0]
    assert commands[0] == {
        "command": "deleteClient",
        "username": "linx_tenant.app-1.v2",
    }
    assert commands[1] == {
        "command": "deleteRole",
        "rolename": "tenant-app-1.v2",
    }
    assert commands[-1] == {
        "command": "createClient",
        "username": "linx_tenant.app-1.v2",
        "password": "pass-v2",
        "roles": [{"rolename": "tenant-app-1.v2"}],
    }
    assert not any(
        command.get("username") == "linx_tenant.app-1" for command in commands
    )


def test_delete_tenant_version_and_all_and_purge_versions():
    captured, executor = _commands(lambda commands: [{} for _ in commands])

    client = _client(executor)
    client.delete_tenant_version("app-1", 2)
    assert captured[-1] == [
        {"command": "deleteClient", "username": "linx_tenant.app-1.v2"},
        {"command": "deleteRole", "rolename": "tenant-app-1.v2"},
    ]

    client.purge_versions("app-1", [1, 3])
    commands = captured[-1]
    assert {
        "command": "deleteClient",
        "username": "linx_tenant.app-1",
    } in commands
    assert {
        "command": "deleteClient",
        "username": "linx_tenant.app-1.v3",
    } in commands
    assert len(commands) == 4

    client.delete_tenant_all("app-1", [3, 2])
    commands = captured[-1]
    users = [c["username"] for c in commands if c["command"] == "deleteClient"]
    assert users == [
        "linx_tenant.app-1",
        "linx_tenant.app-1.v2",
        "linx_tenant.app-1.v3",
    ]
