import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import (
    mqtt_tenant_publish_topic,
    mqtt_tenant_role,
    mqtt_tenant_subscribe_topic,
    mqtt_tenant_user,
)

from control_api.mqtt_admin import MqttAdminClient


def _client(executor):
    return MqttAdminClient(
        "mosquitto", 8883, "admin", "secret", executor=executor
    )


def test_provision_tenant_builds_role_and_client_commands():
    captured: list[list[dict]] = []

    def executor(commands):
        captured.append(commands)
        return [{} for _ in commands]

    _client(executor).provision_tenant("app-1", "derived-pass")

    commands = captured[0]
    role = mqtt_tenant_role("app-1")
    user = mqtt_tenant_user("app-1")
    assert commands[0] == {"command": "createRole", "rolename": role}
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
    ]
    assert commands[-1] == {
        "command": "createClient",
        "username": user,
        "password": "derived-pass",
        "roles": [{"rolename": role}],
    }


def test_delete_tenant_builds_client_and_role_commands():
    captured: list[list[dict]] = []

    def executor(commands):
        captured.append(commands)
        return [{} for _ in commands]

    _client(executor).delete_tenant("app-1")

    assert captured[0] == [
        {"command": "deleteClient", "username": mqtt_tenant_user("app-1")},
        {"command": "deleteRole", "rolename": mqtt_tenant_role("app-1")},
    ]


def test_duplicate_errors_are_ignored_for_idempotency():
    def executor(commands):
        return [{"error": "Role already exists"} for _ in commands]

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
