"""Cliente administrativo do Mosquitto (Dynamic Security) por tenant.

Cada aplicação recebe um client ``linx_tenant.{app_id}`` com um role cujas
ACLs cobrem apenas ``application/{app_id}/...``. O plugin de Dynamic Security
do Mosquitto aplica as mudanças em memória de imediato (hot) e persiste o
``dynamic-security.json`` — não é preciso reiniciar o broker.

Os comandos são enviados ao tópico de controle
``$CONTROL/dynamic-security/v1`` por um usuário administrativo do dynsec. A
execução é injetável nos testes (``executor``) para não depender de broker.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable
from typing import Any

from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import (
    mqtt_tenant_publish_topic,
    mqtt_tenant_role,
    mqtt_tenant_subscribe_topic,
    mqtt_tenant_user,
)

CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = "$CONTROL/dynamic-security/v1/response"

CommandExecutor = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]


def _is_already_exists(error: str) -> bool:
    normalized = error.lower()
    return "already exists" in normalized or "duplicate" in normalized


class MqttAdminClient:
    """Provisiona clients/roles por tenant no Mosquitto Dynamic Security."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        use_tls: bool = True,
        ca_cert: str | None = None,
        timeout: float = 5.0,
        executor: CommandExecutor | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._ca_cert = ca_cert
        self._timeout = timeout
        self._executor = executor

    def provision_tenant(self, app_id: str, password: str) -> None:
        """Cria (ou atualiza) role e client do tenant, com ACLs restritas."""
        role = mqtt_tenant_role(app_id)
        user = mqtt_tenant_user(app_id)
        commands: list[dict[str, Any]] = [
            {"command": "createRole", "rolename": role},
            {
                "command": "addRoleACL",
                "rolename": role,
                "acltype": "subscribePattern",
                "topic": mqtt_tenant_subscribe_topic(app_id),
                "allow": True,
                "priority": 1,
            },
            {
                "command": "addRoleACL",
                "rolename": role,
                "acltype": "publishClientSend",
                "topic": mqtt_tenant_publish_topic(app_id),
                "allow": True,
                "priority": 1,
            },
            {
                "command": "createClient",
                "username": user,
                "password": password,
                "roles": [{"rolename": role}],
            },
        ]
        self._execute(commands, operation="provision_tenant")

    def delete_tenant(self, app_id: str) -> None:
        """Remove o client e o role do tenant (idempotente)."""
        commands: list[dict[str, Any]] = [
            {
                "command": "deleteClient",
                "username": mqtt_tenant_user(app_id),
            },
            {"command": "deleteRole", "rolename": mqtt_tenant_role(app_id)},
        ]
        self._execute(commands, operation="delete_tenant")

    def _execute(
        self, commands: list[dict[str, Any]], *, operation: str
    ) -> list[dict[str, Any]]:
        executor = self._executor or self._paho_execute
        try:
            responses = executor(commands)
        except ExternalServiceError:
            raise
        except Exception as exc:  # noqa: BLE001 - normaliza p/ ExternalService
            raise ExternalServiceError(
                service="mosquitto",
                operation=operation,
                message=str(exc),
                original_error=exc,
            ) from exc

        for command, response in zip(commands, responses):
            error = (response or {}).get("error")
            if error and not _is_already_exists(str(error)):
                raise ExternalServiceError(
                    service="mosquitto",
                    operation=operation,
                    message=f"{command.get('command')}: {error}",
                )
        return responses

    def _paho_execute(
        self, commands: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        import paho.mqtt.client as mqtt

        payload_commands = []
        for command in commands:
            correlation = secrets.token_hex(8)
            payload_commands.append(
                {**command, "correlationData": correlation}
            )

        responses: dict[str, dict[str, Any]] = {}
        done = threading.Event()
        expected = {entry["correlationData"] for entry in payload_commands}

        def on_connect(client, userdata, flags, reason_code, properties):
            client.subscribe(RESPONSE_TOPIC, qos=1)
            client.publish(
                CONTROL_TOPIC,
                json.dumps({"commands": payload_commands}),
                qos=1,
            )

        def on_message(client, userdata, message):
            try:
                data = json.loads(message.payload)
            except ValueError:
                return
            for response in data.get("responses", []):
                correlation = response.get("correlationData")
                if correlation in expected:
                    responses[correlation] = response
            if expected and expected.issubset(responses):
                done.set()

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"linx-admin-{secrets.token_hex(4)}",
        )
        client.username_pw_set(self._username, self._password)
        if self._use_tls:
            client.tls_set(ca_certs=self._ca_cert)
        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(self._host, self._port, keepalive=int(self._timeout))
        client.loop_start()
        try:
            if not done.wait(self._timeout):
                raise TimeoutError(
                    "timeout aguardando resposta do dynamic-security"
                )
        finally:
            client.loop_stop()
            client.disconnect()

        return [
            responses.get(entry["correlationData"], {})
            for entry in payload_commands
        ]
