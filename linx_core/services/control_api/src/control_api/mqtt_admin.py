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
    mqtt_tenant_role_version,
    mqtt_tenant_subscribe_topic,
    mqtt_tenant_user_version,
)

CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = "$CONTROL/dynamic-security/v1/response"

CommandExecutor = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]


def _is_already_exists(error: str) -> bool:
    normalized = error.lower()
    return "already exists" in normalized or "duplicate" in normalized


def _is_not_found(error: str) -> bool:
    normalized = error.lower()
    return "not found" in normalized or "does not exist" in normalized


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

    @staticmethod
    def _provision_commands(
        app_id: str, version: int, password: str
    ) -> list[dict[str, Any]]:
        role = mqtt_tenant_role_version(app_id, version)
        user = mqtt_tenant_user_version(app_id, version)
        return [
            {"command": "deleteClient", "username": user},
            {"command": "deleteRole", "rolename": role},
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
                "command": "addRoleACL",
                "rolename": role,
                "acltype": "publishClientReceive",
                "topic": mqtt_tenant_subscribe_topic(app_id),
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

    @staticmethod
    def _delete_commands(app_id: str, version: int) -> list[dict[str, Any]]:
        return [
            {
                "command": "deleteClient",
                "username": mqtt_tenant_user_version(app_id, version),
            },
            {
                "command": "deleteRole",
                "rolename": mqtt_tenant_role_version(app_id, version),
            },
        ]

    def provision_tenant(self, app_id: str, password: str) -> None:
        """Cria (ou atualiza) role e client legados do tenant (versão 1)."""
        self.provision_tenant_version(app_id, 1, password)

    def provision_tenant_version(
        self, app_id: str, version: int, password: str
    ) -> None:
        """Cria/atualiza apenas a versão pedida, sem tocar nas demais.

        Convergente/idempotente para a mesma versão; versões diferentes ficam
        ativas em paralelo durante o dual (rotação sem downtime).
        """
        commands = self._provision_commands(app_id, version, password)
        self._execute(commands, operation="provision_tenant")

    def delete_tenant(self, app_id: str) -> None:
        """Remove client e role legados do tenant; ausência é ok."""
        self.delete_tenant_version(app_id, 1)

    def delete_tenant_version(self, app_id: str, version: int) -> None:
        """Remove client e role de uma versão específica."""
        commands = self._delete_commands(app_id, version)
        self._execute(commands, operation="delete_tenant")

    def delete_tenant_all(
        self, app_id: str, versions: list[int] | set[int] | tuple[int, ...]
    ) -> None:
        """Remove todas as versões registadas (incluindo legado v1)."""
        ordered = sorted({int(version) for version in versions} | {1})
        commands: list[dict[str, Any]] = []
        for version in ordered:
            commands.extend(self._delete_commands(app_id, version))
        self._execute(commands, operation="delete_tenant")

    def purge_versions(
        self, app_id: str, versions: list[int] | set[int] | tuple[int, ...]
    ) -> None:
        """Remove versões expiradas/anteriores informadas."""
        ordered = sorted({int(version) for version in versions})
        if not ordered:
            return
        commands: list[dict[str, Any]] = []
        for version in ordered:
            commands.extend(self._delete_commands(app_id, version))
        self._execute(commands, operation="purge_tenant_versions")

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

        if len(responses) != len(commands):
            raise ExternalServiceError(
                service="mosquitto",
                operation=operation,
                message=(
                    "dynamic-security returned "
                    f"{len(responses)} responses for {len(commands)} "
                    "commands"
                ),
            )

        for command, response in zip(commands, responses):
            error = (response or {}).get("error")
            if not error:
                continue
            error_text = str(error)
            if _is_already_exists(error_text) or _is_not_found(error_text):
                continue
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
        connection_error: list[str] = []
        expected = {entry["correlationData"] for entry in payload_commands}

        def _fail(message: str) -> None:
            connection_error.append(message)
            done.set()

        def on_connect(client, userdata, flags, reason_code, properties):
            if getattr(reason_code, "is_failure", False):
                _fail(f"connection rejected: {reason_code}")
                return
            client.subscribe(RESPONSE_TOPIC, qos=1)
            client.publish(
                CONTROL_TOPIC,
                json.dumps({"commands": payload_commands}),
                qos=1,
            )

        def on_disconnect(client, userdata, flags, reason_code, properties):
            if done.is_set():
                return
            if getattr(reason_code, "is_failure", False):
                _fail(f"connection lost: {reason_code}")
            else:
                _fail("connection closed before dynamic-security response")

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
            client.tls_set(ca_certs=self._ca_cert or None)
        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        # connect_async + loop_start evita bloquear no socket e permite
        # detectar CONNACK recusado (auth/TLS) via on_connect com erro claro.
        client.connect_async(
            self._host, self._port, keepalive=int(self._timeout)
        )
        client.loop_start()
        try:
            if not done.wait(self._timeout):
                raise TimeoutError(
                    "timeout aguardando resposta do dynamic-security"
                )
            if connection_error:
                raise RuntimeError(connection_error[0])
        finally:
            client.loop_stop()
            client.disconnect()

        return [
            responses.get(entry["correlationData"], {})
            for entry in payload_commands
        ]
