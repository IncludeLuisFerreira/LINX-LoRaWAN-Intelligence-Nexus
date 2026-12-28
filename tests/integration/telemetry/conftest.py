"""Fixtures dos testes de integração de telemetria ponta-a-ponta.

Monta a stack de teste com os serviços reais:

    mosquitto (infra) -> routing (tests/integration/telemetry) -> rabbitmq
    (infra/docker-compose.base.yml) -> telemetry_consumer -> timescaledb

O compose da montagem é `docker-compose.stack.yml`; ele usa os Dockerfiles
reais de `middleware/services/routing` e `client/services/telemetry_consumer`.
Valida que os containers estão no ar antes dos testes e derruba tudo no fim.
Em falha de subida, imprime o estado de cada serviço e a dica de logs.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

import httpx
import jwt
import pika
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from websockets.sync.client import connect as ws_connect

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = Path(HERE).resolve().parents[2]
INFRA_BASE_COMPOSE = os.path.join(ROOT, "infra", "docker-compose.base.yml")
STACK_COMPOSE = os.path.join(HERE, "docker-compose.stack.yml")
INFRA_COMPOSE = os.path.join(ROOT, "infra", "docker-compose.yml")
TEST_ENV_FILE = os.path.join(HERE, "test.env")
BOOTSTRAP_NETWORK = os.path.join(ROOT, "scripts", "bootstrap-network.sh")
GEN_MOSQUITTO_CERTS = os.path.join(ROOT, "infra", "scripts", "gen-mosquitto-certs.sh")

# Chave RSA efêmera (#325): a suíte assina tickets `type=ws` e injeta a pública
# no telemetry_consumer via compose. Nada é escrito em disco nem commitado.
_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_KEY_PEM = _PRIVATE_KEY.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
).decode("utf-8")
PUBLIC_KEY_PEM = (
    _PRIVATE_KEY.public_key()
    .public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    .decode("utf-8")
)
# O compose interpola esta variável do processo; linha única evita problema
# com PEM multilinha. O ConsumerSettings normaliza "\n" para quebra real.
os.environ["JWT_PUBLIC_KEY"] = PUBLIC_KEY_PEM.replace("\n", "\\n")

PROJECT = "lynx-integration"
INFRA_PROJECT = "lynx-integration-infra"
NETWORK = os.environ.get("LINX_NETWORK", "lynx-it-network")
SERVICES = (
    "rabbitmq",
    "timescaledb",
    "telemetry_consumer",
    "telemetry_edge",
    "redis",
    "credential_stub",
    "routing",
)

CONSUMER_HTTP = os.environ.get("IT_CONSUMER_HTTP", "http://127.0.0.1:8011")
TELEMETRY_EDGE_HTTP = os.environ.get("IT_TELEMETRY_EDGE_HTTP", "http://127.0.0.1:8014")


def _read_env(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


_ENV = _read_env(TEST_ENV_FILE)

# Credencial do plano de dados de telemetria (#211/#325): o REST do
# telemetry_consumer exige o header X-Service-Token. O valor deve ser o
# TELEMETRY_SERVICE_TOKEN, distinto do token do plano de controle; o fallback
# para SERVICE_TOKEN mantém stacks antigas funcionando.
SERVICE_TOKEN = (
    os.environ.get("IT_TELEMETRY_SERVICE_TOKEN")
    or _ENV.get("TELEMETRY_SERVICE_TOKEN")
    or os.environ.get("IT_SERVICE_TOKEN")
    or _ENV.get("SERVICE_TOKEN", "test-token")
)

APP_ID = _ENV.get("APP_ID", "3a4b5c6d-1e2f-4a5b-8c7d-9e0f1a2b3c4d")


def _derive_tenant_password(app_id: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode(), app_id.encode(), hashlib.sha256
    ).digest()
    encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return encoded[:40]


TENANT_USER = f"tenant.{APP_ID}"
TENANT_RABBIT_PASSWORD = _derive_tenant_password(
    APP_ID, _ENV.get("RABBITMQ_TENANT_SECRET", "")
)
TENANT_NAMESPACE_REGEX = rf"^linx\.telemetry\.{re.escape(APP_ID)}(\.|$)"
os.environ["RABBITMQ_TENANT_PASSWORD"] = TENANT_RABBIT_PASSWORD

AMQP_PORT = _ENV.get("RABBITMQ_AMQP_PORT", "5672")
MGMT_PORT = _ENV.get("RABBITMQ_MGMT_PORT", "15672")
AMQP_URL = os.environ.get("IT_AMQP_URL") or (
    f"amqp://{_ENV.get('RABBITMQ_ADMIN_USER', 'linx')}:"
    f"{_ENV.get('RABBITMQ_ADMIN_PASSWORD', 'changeme')}@127.0.0.1:{AMQP_PORT}/%2f"
)
DB_USER = _ENV.get("DB_USER", "tenant")
DB_NAME = _ENV.get("DB_NAME", "tenantdb")
EXTERNAL_READ_TOKEN = os.environ.get("IT_EXTERNAL_READ_TOKEN") or _ENV.get(
    "EXTERNAL_READ_TOKEN", "it-external-read-token"
)

UP_TIMEOUT = os.environ.get("IT_UP_TIMEOUT", "300")

RABBIT_MGMT = os.environ.get("IT_RABBIT_MGMT", f"http://127.0.0.1:{MGMT_PORT}")
MGMT_USER = _ENV.get("RABBITMQ_ADMIN_USER", "linx")
MGMT_PASS = _ENV.get("RABBITMQ_ADMIN_PASSWORD", "changeme")
DLQ_NAME = f"linx.telemetry.{APP_ID}.dlq"


def _provision_tenant_rabbitmq(timeout: float = 30.0) -> None:
    auth = (MGMT_USER, MGMT_PASS)
    base = f"{RABBIT_MGMT}/api"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(
                f"{base}/overview", auth=auth, timeout=2
            ).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("management API do RabbitMQ não respondeu")

    user_response = httpx.put(
        f"{base}/users/{TENANT_USER}",
        auth=auth,
        json={"password": TENANT_RABBIT_PASSWORD, "tags": ""},
        timeout=5,
    )
    if user_response.status_code >= 400:
        raise RuntimeError(
            f"falha ao provisionar usuário {TENANT_USER}: "
            f"{user_response.status_code} {user_response.text}"
        )

    permissions = {
        "configure": TENANT_NAMESPACE_REGEX,
        "write": TENANT_NAMESPACE_REGEX,
        "read": TENANT_NAMESPACE_REGEX,
    }
    permission_response = httpx.put(
        f"{base}/permissions/%2F/{TENANT_USER}",
        auth=auth,
        json=permissions,
        timeout=5,
    )
    if permission_response.status_code >= 400:
        raise RuntimeError(
            f"falha ao provisionar permissões de {TENANT_USER}: "
            f"{permission_response.status_code} {permission_response.text}"
        )


def rabbit_queue_stats(queue_name: str) -> dict[str, Any]:
    response = httpx.get(
        f"{RABBIT_MGMT}/api/queues/%2F/{quote(queue_name, safe='')}",
        auth=(MGMT_USER, MGMT_PASS),
        timeout=5,
    )
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    return response.json()

# Auth no broker (#208, allow_anonymous false): o probe publica via docker exec
# dentro do proprio container mosquitto, entao -h localhost; usa a identidade
# `chirpstack` (ACL readwrite application/#), que e quem publica no fluxo real.
# TLS (#81): unico listener e 8883; o CA esta montado no container do broker.
# Portas canonicas do host (mapa unico): 5672/15672/8883.
MQTT_PUB_USER = _ENV.get("MQTT_CHIRPSTACK_USER", "chirpstack")
MQTT_PUB_PASS = _ENV.get("MQTT_CHIRPSTACK_PASSWORD", "")
MQTT_TLS_ARGS = [
    "-p",
    "8883",
    "--cafile",
    "/mosquitto/certs/ca.crt",
]
MQTT_AUTH_ARGS = [
    *MQTT_TLS_ARGS,
    "-u",
    MQTT_PUB_USER,
    "-P",
    MQTT_PUB_PASS,
]
# Identidade somente-leitura (routing) para testar que publicar é negado (#208).
MQTT_READ_USER = _ENV.get("MQTT_ROUTING_USER", "routing")
MQTT_READ_PASS = _ENV.get("MQTT_ROUTING_PASSWORD", "")


def _ensure_mosquitto_certs() -> None:
    """Garante CA/certificado do broker TLS (#81) antes de subir o compose.

    Os certificados são gitignored, então não existem num checkout limpo (CI).
    O gerador é idempotente: não regenera certificados já presentes.
    """
    subprocess.run(["bash", GEN_MOSQUITTO_CERTS], check=True)


def compose(
    *args: str, check: bool = True, input: str | None = None
) -> subprocess.CompletedProcess:
    """Executa `docker compose` sobre a montagem de teste."""
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            PROJECT,
            "--env-file",
            TEST_ENV_FILE,
            "-f",
            STACK_COMPOSE,
            "-f",
            INFRA_BASE_COMPOSE,
            *args,
        ],
        input=input,
        capture_output=True,
        text=True,
        check=check,
        env={**os.environ, "LINX_NETWORK": NETWORK},
    )


def compose_infra(
    *args: str, check: bool = True, input: str | None = None
) -> subprocess.CompletedProcess:
    """Executa `docker compose` sobre o Mosquitto real do stack infra."""
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            INFRA_PROJECT,
            "--env-file",
            TEST_ENV_FILE,
            "-f",
            INFRA_COMPOSE,
            *args,
        ],
        input=input,
        capture_output=True,
        text=True,
        check=check,
        env={**os.environ, "LINX_NETWORK": NETWORK},
    )


def _ensure_network() -> None:
    """Garante a rede compartilhada usada por infra e pela montagem de teste."""
    subprocess.run(
        ["bash", BOOTSTRAP_NETWORK, NETWORK],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "LINX_NETWORK": NETWORK},
    )


def _services_state() -> dict[str, dict[str, Any]]:
    """Retorna {serviço: {state, health, name}} a partir de `compose ps`."""
    result = compose("ps", "-a", "--format", "json", check=False)
    services: dict[str, dict[str, Any]] = {}
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        service = item.get("Service")
        if service:
            services[service] = {
                "state": (item.get("State") or "").lower(),
                "health": (item.get("Health") or "").lower(),
                "name": item.get("Name", service),
            }
    return services


def _is_up(info: dict[str, Any]) -> bool:
    if info["state"] != "running":
        return False
    if info["health"] and info["health"] != "healthy":
        return False
    return True


def _preflight() -> None:
    """Aborta com mensagem clara se algum serviço não estiver no ar."""
    states = _services_state()
    down = [
        (name, states.get(name))
        for name in SERVICES
        if name not in states or not _is_up(states[name])
    ]
    if not down:
        return

    lines = ["", "✗ Serviços da stack de integração fora do ar:"]
    for name, info in down:
        if info is None:
            lines.append(f"  - {name}: não encontrado no `compose ps`")
        else:
            lines.append(
                f"  - {name} ({info['name']}): "
                f"state={info['state'] or '?'} health={info['health'] or '-'}"
            )
    lines.append("")
    lines.append(
        "Veja os logs: docker compose -p lynx-integration "
        f"--env-file {TEST_ENV_FILE} -f {STACK_COMPOSE} "
        f"-f {INFRA_BASE_COMPOSE} logs <serviço>"
    )
    lines.append("")
    raise RuntimeError("\n".join(lines))


def _dump_logs(focus: Iterator[str]) -> None:
    for name in focus:
        result = compose("logs", "--tail", "40", name, check=False)
        print(f"\n----- logs: {name} -----")
        print(result.stdout or result.stderr)


def _dump_infra_logs() -> None:
    result = compose_infra("logs", "--tail", "40", "mosquitto", check=False)
    print("\n----- logs: infra mosquitto -----")
    print(result.stdout or result.stderr)


@pytest.fixture(scope="session", autouse=True)
def stack() -> Iterator[None]:
    """Sobe Mosquitto do infra + montagem de teste, valida e derruba no fim."""
    _ensure_network()
    _ensure_mosquitto_certs()

    try:
        # check=False: deixa o bloco abaixo imprimir stdout/stderr do compose e
        # os logs do broker em vez de estourar CalledProcessError sem diagnóstico.
        infra_up = compose_infra(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            UP_TIMEOUT,
            "mosquitto",
            check=False,
        )
        if infra_up.returncode != 0:
            print(infra_up.stdout)
            print(infra_up.stderr)
            _dump_infra_logs()
            pytest.exit("falha ao subir o mosquitto do stack infra", returncode=1)

        rabbit_up = compose(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            UP_TIMEOUT,
            "rabbitmq",
            check=False,
        )
        if rabbit_up.returncode != 0:
            print(rabbit_up.stdout)
            print(rabbit_up.stderr)
            _dump_logs(iter(("rabbitmq",)))
            pytest.exit("falha ao subir o rabbitmq", returncode=1)

        _provision_tenant_rabbitmq()

        up = compose(
            "up",
            "-d",
            "--build",
            "--wait",
            "--wait-timeout",
            UP_TIMEOUT,
            *SERVICES,
            check=False,
        )
        if up.returncode != 0:
            print(up.stdout)
            print(up.stderr)
            with contextlib.suppress(RuntimeError):
                _preflight()
            _dump_logs(iter(("telemetry_consumer", "routing", "rabbitmq")))
            _dump_infra_logs()
            pytest.exit("falha ao subir a stack de integração", returncode=1)

        _preflight()
        _wait_consumer()
        _wait_pipeline()
        yield
    finally:
        compose("down", "-v", "--remove-orphans", check=False)
        compose_infra("down", "-v", "--remove-orphans", check=False)


def _wait_consumer(timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            response = httpx.get(f"{CONSUMER_HTTP}/health", timeout=2)
            if response.status_code == 200:
                return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.5)
    _preflight()
    raise RuntimeError(f"telemetry_consumer não respondeu em {timeout}s ({last})")


def _publish_probe(dev: str) -> None:
    payload = json.dumps(
        {
            "deviceInfo": {"devEui": dev, "applicationId": APP_ID},
            "object": {"temperature": 1.0},
            "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "rxInfo": [{"rssi": -1, "snr": 0.0}],
        }
    )
    compose_infra(
        "exec",
        "-T",
        "mosquitto",
        "mosquitto_pub",
        "-h",
        "localhost",
        *MQTT_AUTH_ARGS,
        "-t",
        f"application/{APP_ID}/device/{dev}/event/up",
        "-m",
        payload,
        check=False,
    )


_COUNT_SQL = (
    "select count(*) from telemetry "
    "where app_id = :'app_id' and dev_eui = :'dev_eui';\n"
)


def _db_count(dev: str) -> str:
    result = compose(
        "exec",
        "-T",
        "timescaledb",
        "psql",
        "-U",
        DB_USER,
        "-d",
        DB_NAME,
        "-tA",
        "-v",
        f"app_id={APP_ID}",
        "-v",
        f"dev_eui={dev}",
        check=False,
        input=_COUNT_SQL,
    )
    return result.stdout.strip()


def _wait_pipeline(timeout: float = 60.0) -> None:
    """Prontidão funcional: MQTT -> routing -> rabbitmq -> consumer -> DB.

    `routing` não expõe healthcheck HTTP; publicar um uplink de probe e
    aguardar a linha no banco garante que toda a cadeia está assinando e
    persistindo antes dos testes.
    """
    dev = "70b3d57edfffffff"
    deadline = time.time() + timeout
    while time.time() < deadline:
        _publish_probe(dev)
        time.sleep(1.5)
        if _db_count(dev) not in ("", "0"):
            return
    _preflight()
    _dump_logs(iter(("routing", "telemetry_consumer")))
    raise RuntimeError(
        "pipeline de telemetria não ficou pronto em "
        f"{timeout}s (MQTT -> routing -> rabbitmq -> consumer -> DB)"
    )


# --------------------------------------------------------------------------
# Helpers expostos como fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def publish_amqp() -> Any:
    """Publica um envelope diretamente na exchange do tenant (via AMQP)."""

    def _publish(
        envelope: dict[str, Any], dev_eui: str | None = None, event_type: str = "up"
    ) -> bool:
        dev = dev_eui or envelope["dev_eui"]
        routing_key = f"application.{APP_ID}.device.{dev}.{event_type}"
        connection = pika.Connection(
            pika.URLParameters(AMQP_URL),
            timeout=10,
        )
        try:
            channel = connection.channel()
            channel.exchange_declare(
                exchange=f"linx.telemetry.{APP_ID}",
                exchange_type="topic",
                durable=True,
            )
            confirmed = threading.Event()
            returned: list[bool] = []

            def on_confirm(frame) -> None:
                confirmed.set()

            def on_return(channel, method, properties, body) -> None:
                returned.append(True)

            channel.confirm_delivery(on_confirm)
            channel.add_on_return_callback(on_return)
            channel.basic_publish(
                exchange=f"linx.telemetry.{APP_ID}",
                routing_key=routing_key,
                body=json.dumps(envelope).encode(),
                properties=pika.BasicProperties(
                    content_type="application/json",
                    delivery_mode=2,
                ),
                mandatory=True,
            )
            if not confirmed.wait(10):
                raise TimeoutError("broker não confirmou a publicação AMQP")
            return not returned
        finally:
            connection.close()

    return _publish


_CANONICAL_PUBLISH_SCRIPT = """
import os
from linx_shared.messaging.pika_adapter import PikaPublisher
from linx_shared.messaging.publisher import CanonicalEventPublisher
from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

event = CanonicalUplinkEvent.model_validate_json(
    os.environ["CANONICAL_EVENT_JSON"]
)
publisher = CanonicalEventPublisher(PikaPublisher(os.environ["RABBIT_URL"]))
try:
    publisher.publish(event)
finally:
    publisher.close()
"""


@pytest.fixture
def publish_canonical() -> Any:
    """Publica via CanonicalEventPublisher real em
    ``linx.telemetry.{app_id}.events``.

    É o mesmo publisher usado pela rota de ingestão externa
    (``control_api.routes.ingest``), inclusive com declaração de topologia em
    ``tenant.{app_id}.canonical``.
    """

    def _publish(event: dict[str, Any]) -> bool:
        result = compose(
            "exec",
            "-T",
            "-e",
            f"CANONICAL_EVENT_JSON={json.dumps(event)}",
            "telemetry_consumer",
            "python",
            "-c",
            _CANONICAL_PUBLISH_SCRIPT,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "falha ao publicar evento canônico: " + (result.stderr or result.stdout)
            )
        return True

    return _publish


@pytest.fixture
def publish_mqtt() -> Any:
    """Publica um uplink MQTT no mosquitto (mesmo caminho do gateway real)."""

    def _publish(topic: str, payload: dict[str, Any]) -> None:
        result = compose_infra(
            "exec",
            "-T",
            "mosquitto",
            "mosquitto_pub",
            "-h",
            "localhost",
            *MQTT_AUTH_ARGS,
            "-t",
            topic,
            "-m",
            json.dumps(payload),
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "mosquitto_pub falhou: " + (result.stderr or result.stdout)
            )

    return _publish


@pytest.fixture
def mqtt_publish_delivered() -> Any:
    """Publica no broker como `username`/`password` e diz se a mensagem foi
    DE FATOS entregue a um assinante legítimo (chirpstack, readwrite
    application/#).

    Verificação por entrega, não por rc: em QoS 0 um PUBLISH negado pela ACL
    é silenciosamente descartado pelo broker e o `mosquitto_pub` sai com rc 0
    de todo modo. O que diferencia 'permitido' de 'negado' e a presenca (ou
    ausencia) da mensagem no assinante.
    """

    def _delivered(
        topic: str,
        marker: str,
        username: str,
        password: str,
    ) -> bool:
        auth = f'-u "{username}" -P "{password}"' if username else ""
        # Retained + QoS 1 elimina a corrida de associacao lenta: o broker
        # entrega a mensagem ao assinante mesmo se ele conectar depois do
        # PUBLISH. Publicacao negada (anonimo/ACL) nao grava retained,
        # entao continua resultando em MISS.
        tls = " ".join(MQTT_TLS_ARGS)
        shell = (
            f"mosquitto_sub -h localhost {tls}"
            f" -u {MQTT_PUB_USER} -P {MQTT_PUB_PASS}"
            f" -t '{topic}' -q 1 -C 1 -W 8 > /tmp/probe.out 2>/dev/null & "
            "sleep 0.5; "
            f"mosquitto_pub -h localhost {tls} {auth} -q 1 -r "
            f"-t '{topic}' -m '{marker}' > /dev/null 2>&1; "
            "sleep 1.5; "
            f"grep -q '{marker}' /tmp/probe.out && echo GOT || echo MISS"
        )
        result = compose_infra(
            "exec",
            "-T",
            "mosquitto",
            "sh",
            "-c",
            shell,
            check=False,
        )
        return "GOT" in (result.stdout or "")

    return _delivered


def _ws_ticket(app_id: str, ttl_seconds: int = 60) -> str:
    """Assina ticket efêmero `type=ws` para o WebSocket de telemetria."""
    now = int(time.time())
    return jwt.encode(
        {
            "sub": "integration-user",
            "type": "ws",
            "app_id": app_id,
            "iss": "linx-identity-api",
            "aud": "linx-telemetry",
            "iat": now,
            "exp": now + ttl_seconds,
        },
        PRIVATE_KEY_PEM,
        algorithm="RS256",
    )


@pytest.fixture
def ws_open() -> Any:
    """Abre uma conexão WS autenticada com ticket efêmero."""

    def _open(timeout: float = 10.0) -> Any:
        ticket = quote(_ws_ticket(APP_ID), safe="")
        url = (
            f"{CONSUMER_HTTP.replace('http', 'ws')}"
            f"/ws/telemetry/{APP_ID}?ticket={ticket}"
        )
        return ws_connect(url, open_timeout=timeout)

    return _open


@pytest.fixture
def db_scalar() -> Any:
    """Executa um SELECT no TimescaleDB e retorna o valor escalar."""

    def _scalar(sql: str) -> str:
        result = compose(
            "exec",
            "-T",
            "timescaledb",
            "psql",
            "-U",
            DB_USER,
            "-d",
            DB_NAME,
            "-tAc",
            sql,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("psql falhou: " + (result.stderr or result.stdout))
        return result.stdout.strip()

    return _scalar


@pytest.fixture
def db_count() -> Any:
    """Conta linhas de telemetria do device no app de teste (SQL parameterizado)."""

    return _db_count


@pytest.fixture
def dlq_messages() -> Any:
    """Total de mensagens retidas na DLQ do tenant, via API de gestao do RabbitMQ."""

    def _messages(queue: str = DLQ_NAME) -> int:
        response = httpx.get(
            f"{RABBIT_MGMT}/api/queues/%2f/{queue}",
            auth=(MGMT_USER, MGMT_PASS),
            timeout=10,
        )
        response.raise_for_status()
        return int(response.json().get("messages", 0))

    return _messages


@pytest.fixture
def rest_get() -> Any:
    def _get(path: str) -> Any:
        return httpx.get(
            f"{CONSUMER_HTTP}{path}",
            headers={"X-Service-Token": SERVICE_TOKEN},
            timeout=10,
        )

    return _get
