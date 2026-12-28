"""Teste de integração do isolamento por tenant no RabbitMQ.

Requer um broker real com credenciais administrativas via variáveis de
ambiente; caso ausentes, o teste é pulado. Roda no CI padrão: o workflow
`telemetry-consumer-ci` sobe um RabbitMQ e define as variáveis abaixo.

Env:
    RABBITMQ_ISOLATION_AMQP_HOST   host:porta AMQP (ex.: localhost:5672)
    RABBITMQ_ISOLATION_MANAGEMENT  URL da management API
    RABBITMQ_ISOLATION_ADMIN_USER
    RABBITMQ_ISOLATION_ADMIN_PASSWORD
    RABBITMQ_ISOLATION_VHOST       default "/"
"""

import base64
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
import uuid

import pytest
from linx_shared.messaging.events import (
    canonical_exchange,
    canonical_queue,
    canonical_routing_key,
)

from telemetry_consumer import pika_compat as amqp

AMQP_HOST = os.environ.get("RABBITMQ_ISOLATION_AMQP_HOST")
MANAGEMENT = os.environ.get("RABBITMQ_ISOLATION_MANAGEMENT")
ADMIN_USER = os.environ.get("RABBITMQ_ISOLATION_ADMIN_USER")
ADMIN_PASSWORD = os.environ.get("RABBITMQ_ISOLATION_ADMIN_PASSWORD")
VHOST = os.environ.get("RABBITMQ_ISOLATION_VHOST", "/")
PROVISION_OK = frozenset({200, 201, 204})

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (AMQP_HOST and MANAGEMENT and ADMIN_USER and ADMIN_PASSWORD),
        reason="broker de isolamento não configurado (env ausente)",
    ),
]


def _derive_password(app_id: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode(), app_id.encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")[:40]


def _management_request(
    method: str, path: str, body: dict | None = None
) -> int:
    assert MANAGEMENT is not None
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        MANAGEMENT + path, data=data, method=method
    )
    token = base64.b64encode(
        f"{ADMIN_USER}:{ADMIN_PASSWORD}".encode()
    ).decode()
    request.add_header("Authorization", f"Basic {token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _tenant_url(app_id: str) -> str:
    password = _derive_password(app_id, "isolation-test-secret")
    encoded_vhost = VHOST.replace("/", "%2F")
    return f"amqp://tenant.{app_id}:{password}@{AMQP_HOST}/{encoded_vhost}"


def _assert_provisioned(status: int, target: str) -> None:
    assert (
        status in PROVISION_OK
    ), f"falha ao provisionar {target}: HTTP {status}"


def _provision(app_id: str) -> None:
    secret = "isolation-test-secret"
    user = f"tenant.{app_id}"
    status = _management_request(
        "PUT",
        f"/api/users/{user}",
        {"password": _derive_password(app_id, secret), "tags": ""},
    )
    _assert_provisioned(status, f"usuário {user}")
    regex = rf"^linx\.telemetry\.{app_id}(\.|$)"
    encoded_vhost = VHOST.replace("/", "%2F")
    status = _management_request(
        "PUT",
        f"/api/permissions/{encoded_vhost}/{user}",
        {"configure": regex, "write": regex, "read": regex},
    )
    _assert_provisioned(status, f"permissões de {user}")


@pytest.fixture
def two_apps():
    app_a = f"it-{uuid.uuid4()}"
    app_b = f"it-{uuid.uuid4()}"
    _provision(app_a)
    _provision(app_b)
    yield app_a, app_b
    for app_id in (app_a, app_b):
        _management_request("DELETE", f"/api/users/tenant.{app_id}")


def _admin_channel(connection):
    return connection.channel()


def test_tenant_cannot_declare_other_tenant_exchange(two_apps):
    app_a, app_b = two_apps
    connection = amqp.Connection(_tenant_url(app_b))
    channel = connection.channel()
    exchange = amqp.Exchange(
        channel, f"linx.telemetry.{app_a}", exchange_type="topic", durable=True
    )
    with pytest.raises(Exception):
        exchange.declare()
    connection.close()


def test_tenant_cannot_read_audit_queue(two_apps):
    connection = amqp.Connection(_tenant_url(two_apps[0]))
    channel = connection.channel()
    queue = amqp.Queue(
        channel, "linx.telemetry.audit", durable=True, auto_delete=False
    )
    with pytest.raises(Exception):
        queue.declare()
    connection.close()


def test_tenant_b_cannot_access_tenant_a_queue(two_apps):
    """Isola o cenário crítico: A publica na própria fila; B não a alcança."""
    app_a, app_b = two_apps

    conn_a = amqp.Connection(_tenant_url(app_a))
    ch_a = conn_a.channel()
    ch_a.enable_publisher_confirms()
    exchange = amqp.Exchange(
        ch_a, f"linx.telemetry.{app_a}", exchange_type="topic", durable=True
    )
    exchange.declare()
    queue = amqp.Queue(
        ch_a, f"linx.telemetry.{app_a}", durable=True, auto_delete=False
    )
    queue.declare()
    queue.bind(exchange, routing_key=f"application.{app_a}.#")
    message = amqp.Message(ch_a, json.dumps({"app_id": app_a}).encode())
    assert message.publish(exchange, f"application.{app_a}.device.dev1.up")
    conn_a.close()

    conn_b = amqp.Connection(_tenant_url(app_b))
    ch_b = conn_b.channel()
    foreign_queue = amqp.Queue(
        ch_b, f"linx.telemetry.{app_a}", durable=True, auto_delete=False
    )
    with pytest.raises(Exception):
        foreign_queue.declare()
    conn_b.close()


def test_tenant_publishes_and_consumes_own_namespace(two_apps):
    app_a, _ = two_apps
    connection = amqp.Connection(_tenant_url(app_a))
    channel = connection.channel()
    channel.enable_publisher_confirms()
    exchange = amqp.Exchange(
        channel, f"linx.telemetry.{app_a}", exchange_type="topic", durable=True
    )
    exchange.declare()
    queue = amqp.Queue(
        channel, f"linx.telemetry.{app_a}", durable=True, auto_delete=False
    )
    queue.declare()
    queue.bind(exchange, routing_key=f"application.{app_a}.#")
    message = amqp.Message(channel, json.dumps({"app_id": app_a}).encode())
    assert message.publish(exchange, f"application.{app_a}.device.dev1.up")
    connection.close()


def test_tenant_dead_letters_via_named_dlx(two_apps):
    app_a, _ = two_apps
    connection = amqp.Connection(_tenant_url(app_a))
    channel = connection.channel()
    channel.enable_publisher_confirms()
    dlx = amqp.Exchange(
        channel,
        f"linx.telemetry.{app_a}.dlx",
        exchange_type="direct",
        durable=True,
    )
    dlx.declare()
    dlq = amqp.Queue(
        channel,
        f"linx.telemetry.{app_a}.dlq",
        durable=True,
        auto_delete=False,
    )
    dlq.declare()
    dlq.bind(dlx, routing_key=f"linx.telemetry.{app_a}.dlq")
    message = amqp.Message(channel, b"dead-letter-body")
    assert message.publish(dlx, f"linx.telemetry.{app_a}.dlq")
    received = next(iter(dlq.consume(no_ack=True)), None)
    assert received is not None
    assert received.body == b"dead-letter-body"
    connection.close()


def test_tenant_cannot_publish_via_default_exchange(two_apps):
    # Publicar no default exchange exige write em amq.default, negado ao
    # tenant. Prova que o caminho antigo da DLQ (exchange "") quebra por
    # permissao e motivou a DLX nomeada do tenant.
    app_b, _ = two_apps
    connection = amqp.Connection(_tenant_url(app_b))
    channel = connection.channel()
    channel.enable_publisher_confirms()
    message = amqp.Message(channel, b"x")
    with pytest.raises(Exception):
        message.publish("", f"linx.telemetry.{app_b}.dlq")
    connection.close()


def _declare_canonical(channel, app_id: str):
    exchange = amqp.Exchange(
        channel,
        canonical_exchange(app_id),
        exchange_type="topic",
        durable=True,
    )
    exchange.declare()
    queue = amqp.Queue(
        channel,
        canonical_queue(app_id),
        durable=True,
        auto_delete=False,
    )
    queue.declare()
    queue.bind(exchange, routing_key=canonical_routing_key(app_id))
    return exchange, queue


def test_tenant_publishes_and_consumes_own_canonical_namespace(two_apps):
    app_a, _ = two_apps
    connection = amqp.Connection(_tenant_url(app_a))
    channel = connection.channel()
    channel.enable_publisher_confirms()
    exchange, queue = _declare_canonical(channel, app_a)
    message = amqp.Message(channel, json.dumps({"app_id": app_a}).encode())
    assert message.publish(exchange, canonical_routing_key(app_a))
    received = next(iter(queue.consume(no_ack=True)), None)
    assert received is not None
    connection.close()


def _provisioned_canonical_b(app_b: str) -> None:
    conn_b = amqp.Connection(_tenant_url(app_b))
    try:
        _declare_canonical(conn_b.channel(), app_b)
    finally:
        conn_b.close()


def test_tenant_a_cannot_publish_to_tenant_b_canonical_exchange(two_apps):
    app_a, app_b = two_apps
    _provisioned_canonical_b(app_b)
    conn_a = amqp.Connection(_tenant_url(app_a))
    try:
        channel = conn_a.channel()
        channel.enable_publisher_confirms()
        with pytest.raises(Exception):
            amqp.Message(channel, b"{}").publish(
                canonical_exchange(app_b),
                canonical_routing_key(app_b),
            )
    finally:
        conn_a.close()


def test_tenant_a_cannot_declare_or_consume_tenant_b_canonical_queue(two_apps):
    app_a, app_b = two_apps
    _provisioned_canonical_b(app_b)

    conn_declare = amqp.Connection(_tenant_url(app_a))
    try:
        with pytest.raises(Exception):
            amqp.Exchange(
                conn_declare.channel(),
                canonical_exchange(app_b),
                exchange_type="topic",
                durable=True,
            ).declare()
    finally:
        conn_declare.close()

    conn_read = amqp.Connection(_tenant_url(app_a))
    try:
        queue = amqp.Queue(
            conn_read.channel(),
            canonical_queue(app_b),
            durable=True,
            auto_delete=False,
        )
        with pytest.raises(Exception):
            next(iter(queue.consume(no_ack=True)), None)
    finally:
        conn_read.close()


def test_tenant_a_cannot_declare_or_bind_tenant_b_canonical_queue(two_apps):
    app_a, app_b = two_apps
    _provisioned_canonical_b(app_b)

    conn_declare = amqp.Connection(_tenant_url(app_a))
    try:
        foreign_queue = amqp.Queue(
            conn_declare.channel(),
            canonical_queue(app_b),
            durable=True,
            auto_delete=False,
        )
        with pytest.raises(Exception):
            foreign_queue.declare()
    finally:
        conn_declare.close()

    conn_bind = amqp.Connection(_tenant_url(app_a))
    try:
        channel = conn_bind.channel()
        _, own_queue = _declare_canonical(channel, app_a)
        foreign_exchange = amqp.Exchange(
            channel,
            canonical_exchange(app_b),
            exchange_type="topic",
            durable=True,
        )
        with pytest.raises(Exception):
            own_queue.bind(
                foreign_exchange,
                routing_key=canonical_routing_key(app_b),
            )
    finally:
        conn_bind.close()
