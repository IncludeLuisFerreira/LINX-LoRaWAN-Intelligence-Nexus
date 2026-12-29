"""Consumidor ao vivo do telemetry_edge do tenant.

O middleware publica cada envelope no exchange topic da aplicação
(``linx.telemetry.{app_id}``) com routing key
``application.{app_id}.device.{dev_eui}.{event_type}``. Este módulo consome a
fila dedicada do edge (``linx.telemetry.{app_id}.edge``), ligada apenas ao
exchange do próprio tenant com ``application.{app_id}.#``, e entrega
``(app_id, TelemetryItem)`` ao handler.

O edge do tenant não grava no store: o handler apenas faz fan-out ao vivo
(SSE/webhooks) via ``Fanout.publish``.

A decodificação e a declaração de topologia são funções puras/injetáveis para
serem testadas sem broker real.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from typing import Any, Awaitable, Callable

from linx_shared.observability.emf import EmfEmitter, MetricSample
from linx_shared.observability.metrics import (
    METRIC_EDGE_CONSUMED,
    METRIC_EDGE_CROSS_TENANT_DROPPED,
    METRIC_EDGE_LATENCY,
    METRIC_EDGE_REJECTED,
    SERVICE_TELEMETRY_EDGE,
)

from telemetry_edge import models
from telemetry_edge.auth import same_app
from telemetry_edge.config import ConsumerSettings

logger = logging.getLogger(__name__)

Handler = Callable[[str, models.TelemetryItem], Awaitable[None]]

_ROUTING_KEY_PARTS = 5

# Vocabulário externo → o mesmo ``event_type`` do caminho legado (ChirpStack
# publica ``up``). Sem isso, webhooks/SSE com filtro ``up`` e a dedup por
# ``(app_id, dev_eui, time, event_type)`` divergem entre os dois caminhos.
_CANONICAL_EVENT_TYPES = {"uplink": "up", "join": "join", "status": "status"}


def parse_canonical_routing_key(routing_key: str) -> str:
    """Extrai o ``app_id`` de ``tenant.{app_id}.canonical``.

    Formato único aceito; qualquer desvio é rejeitado para que a routing key
    nunca seja usada como origem de um ``app_id`` ambíguo. O ``app_id``
    precisa ser UUID (contrato do ``CanonicalUplinkEvent``).
    """
    parts = (routing_key or "").split(".")
    if len(parts) != 3 or parts[0] != "tenant" or parts[2] != "canonical":
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    app_id = parts[1]
    if not app_id:
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    try:
        uuid.UUID(app_id)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"app_id canônico não é UUID: {app_id!r}") from exc
    return app_id


def parse_routing_key(routing_key: str) -> tuple[str, str, str]:
    """Extrai ``(app_id, dev_eui, event_type)`` da routing key.

    Formato aceito: ``application.{app_id}.device.{dev_eui}.{event_type}``.
    Qualquer desvio é rejeitado para que a routing key nunca seja usada como
    origem de um ``app_id`` ambíguo.
    """
    parts = (routing_key or "").split(".")
    if (
        len(parts) != _ROUTING_KEY_PARTS
        or parts[0] != "application"
        or parts[2] != "device"
        or not all(parts[i] for i in (1, 3, 4))
    ):
        raise ValueError(f"routing key inválida: {routing_key!r}")
    return parts[1], parts[3], parts[4]


def decode_envelope(
    routing_key: str, body: bytes | str | dict[str, Any]
) -> tuple[str, models.TelemetryItem]:
    """Decodifica a mensagem e devolve ``(app_id, item)``.

    O ``app_id`` vem exclusivamente da routing key. Se o corpo trouxer um
    ``app_id`` divergente, a mensagem é rejeitada (defesa contra payload que
    tenta escrever telemetria em outro tenant).

    Aceita dois contratos: o legado ``application.{app}.device.{eui}.{type}``
    e o canônico ``tenant.{app}.canonical``.
    """
    if (routing_key or "").split(".", 1)[0] == "tenant":
        return _decode_canonical(routing_key, body)

    app_id, dev_eui, event_type = parse_routing_key(routing_key)
    try:
        envelope = json.loads(body) if not isinstance(body, dict) else body
    except (ValueError, TypeError) as exc:
        raise ValueError(f"envelope JSON inválido: {exc}") from exc
    if not isinstance(envelope, dict):
        raise ValueError("envelope deve ser um objeto JSON")

    body_app_id = envelope.get("app_id")
    if body_app_id is not None and str(body_app_id) != app_id:
        raise ValueError(
            "app_id do envelope diverge da routing key: "
            f"{body_app_id!r} != {app_id!r}"
        )

    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("campo 'payload' ausente ou não é objeto")

    item = models.TelemetryItem(
        dev_eui=str(envelope.get("dev_eui") or dev_eui),
        event_type=str(envelope.get("event_type") or event_type),
        payload=payload,
        timestamp=models.parse_timestamp(envelope.get("timestamp")),
        rssi=envelope.get("rssi"),
        snr=envelope.get("snr"),
        envelope_id=envelope.get("envelope_id"),
    )
    return app_id, item


def _decode_canonical(
    routing_key: str, body: bytes | str | dict[str, Any]
) -> tuple[str, models.TelemetryItem]:
    """Decodifica ``CanonicalUplinkEvent`` na exchange canônica do tenant.

    Campos de proveniência (``payload_raw``, ``provider``,
    ``network_connection_id``) sobrescrevem ``decoded`` para nunca dependerem
    do payload do provedor.
    """
    app_id = parse_canonical_routing_key(routing_key)
    try:
        envelope = json.loads(body) if not isinstance(body, dict) else body
    except (ValueError, TypeError) as exc:
        raise ValueError(f"envelope JSON inválido: {exc}") from exc
    if not isinstance(envelope, dict):
        raise ValueError("envelope deve ser um objeto JSON")

    body_app_id = envelope.get("app_id")
    if str(body_app_id) != app_id:
        raise ValueError(
            "app_id do envelope diverge da routing key: "
            f"{body_app_id!r} != {app_id!r}"
        )

    event = envelope.get("event")
    if not isinstance(event, str) or event not in _CANONICAL_EVENT_TYPES:
        raise ValueError(f"event canônico inválido: {event!r}")
    event_type = _CANONICAL_EVENT_TYPES[event]

    dev_eui = envelope.get("dev_eui")
    if not isinstance(dev_eui, str) or not dev_eui:
        raise ValueError("dev_eui canônico ausente ou inválido")

    payload_raw = envelope.get("payload_raw")
    if not isinstance(payload_raw, str):
        raise ValueError("payload_raw canônico ausente ou inválido")

    decoded = envelope.get("decoded")
    if decoded is not None and not isinstance(decoded, dict):
        raise ValueError("decoded canônico deve ser objeto ou nulo")

    radio = envelope.get("radio")
    rssi: int | None = None
    snr: float | None = None
    if radio is not None:
        if not isinstance(radio, dict):
            raise ValueError("radio canônico deve ser objeto ou nulo")
        rssi = radio.get("rssi")
        snr = radio.get("snr")
        if rssi is not None and (
            isinstance(rssi, bool) or not isinstance(rssi, int)
        ):
            raise ValueError("radio.rssi canônico inválido")
        if snr is not None and (
            isinstance(snr, bool) or not isinstance(snr, (int, float))
        ):
            raise ValueError("radio.snr canônico inválido")

    provider = envelope.get("provider")
    if not isinstance(provider, str) or not provider:
        raise ValueError("provider canônico ausente ou inválido")

    network_connection_id = envelope.get("network_connection_id")
    if not isinstance(network_connection_id, str) or not (
        network_connection_id
    ):
        raise ValueError("network_connection_id canônico ausente ou inválido")

    payload: dict[str, Any] = dict(decoded) if decoded else {}
    payload["payload_raw"] = payload_raw
    payload["provider"] = provider
    payload["network_connection_id"] = network_connection_id

    event_id = envelope.get("event_id")
    item = models.TelemetryItem(
        dev_eui=dev_eui,
        event_type=event_type,
        payload=payload,
        timestamp=models.parse_timestamp(envelope.get("timestamp")),
        rssi=rssi,
        snr=snr,
        envelope_id=str(event_id) if event_id is not None else None,
    )
    return app_id, item


def declare_topology(
    amqp: Any,
    channel: Any,
    *,
    queue_name: str,
    exchange_name: str,
    binding_key: str,
    canonical_exchange_name: str,
    canonical_binding_key: str | None = None,
) -> Any:
    """Declara a fila durável do edge do tenant e os exchanges consumidos.

    A fila é durável e não auto-deletável: mensagens de telemetria não podem
    ser perdidas quando o consumidor reinicia. Ela recebe tanto o contrato
    legado (``application.{app_id}.#`` no exchange do tenant) quanto o
    canônico (``tenant.{app_id}.canonical`` em
    ``linx.telemetry.{app_id}.events``).
    """
    exchange = amqp.Exchange(
        channel,
        exchange_name,
        exchange_type="topic",
        durable=True,
    )
    exchange.declare()
    canonical_exchange = amqp.Exchange(
        channel,
        canonical_exchange_name,
        exchange_type="topic",
        durable=True,
    )
    canonical_exchange.declare()
    queue = amqp.Queue(channel, queue_name, durable=True, auto_delete=False)
    queue.declare()
    queue.bind(exchange, routing_key=binding_key)
    if canonical_binding_key is not None:
        queue.bind(canonical_exchange, routing_key=canonical_binding_key)
    return queue


class TelemetryConsumer:
    """Consome a fila do tenant em thread dedicada e chama o handler async."""

    def __init__(
        self,
        settings: ConsumerSettings,
        handler: Handler,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        amqp: Any | None = None,
        connection_factory: Callable[[str], Any] | None = None,
        emitter: EmfEmitter | None = None,
    ) -> None:
        self._settings = settings
        self._handler = handler
        self._loop = loop
        self._emitter = emitter or EmfEmitter(
            SERVICE_TELEMETRY_EDGE,
            app_id=settings.app_id,
            tenant_id=settings.tenant_id or None,
        )
        if amqp is None:
            from linx_shared.messaging import pika_compat as amqp
        self._amqp = amqp
        self._connection_factory = (
            connection_factory or amqp.Connection  # type: ignore[union-attr]
        )
        self._connection: Any = None
        self._channel: Any = None
        self._queue: Any = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def declare_topology(self, channel: Any) -> Any:
        """Declara a fila do edge do tenant; exposto para testes/startup."""
        self._queue = declare_topology(
            self._amqp,
            channel,
            queue_name=self._settings.edge_queue_name,
            exchange_name=self._settings.rabbit_exchange,
            binding_key=self._settings.edge_binding_key,
            canonical_exchange_name=self._settings.canonical_exchange,
            canonical_binding_key=self._settings.canonical_binding_key,
        )
        return self._queue

    def _open(self) -> None:
        self._connection = self._connection_factory(self._settings.rabbit_url)
        self._channel = self._connection.channel()
        self.declare_topology(self._channel)

    def _handle_delivery(self, delivery: Any) -> None:
        routing_key = delivery._method.routing_key
        try:
            app_id, item = decode_envelope(routing_key, delivery.body)
        except ValueError as exc:
            # Mensagem malformada não pode ficar em loop de redelivery.
            logger.warning(
                "descartando mensagem inválida (%s): %s", routing_key, exc
            )
            self._emitter.emit_metric(METRIC_EDGE_REJECTED, 1, "Count")
            delivery.ack()
            return

        if not same_app(app_id, self._settings.app_id):
            logger.warning(
                "descartando mensagem de outro tenant na fila do edge (%s)",
                routing_key,
            )
            self._emitter.emit_metric(
                METRIC_EDGE_CROSS_TENANT_DROPPED, 1, "Count"
            )
            delivery.ack()
            return

        if self._loop is None:
            delivery.nack(requeue=True)
            return
        started = time.monotonic()
        try:
            future: Any = asyncio.run_coroutine_threadsafe(
                self._handler(app_id, item),  # type: ignore[arg-type]
                self._loop,
            )
            future.result(
                timeout=self._settings.consumer_handler_timeout_seconds
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "falha ao processar telemetria app=%s dev_eui=%s",
                app_id,
                item.dev_eui,
            )
            delivery.nack(requeue=True)
            return
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        self._emitter.emit(
            [
                MetricSample(METRIC_EDGE_CONSUMED, 1, "Count"),
                MetricSample(METRIC_EDGE_LATENCY, elapsed_ms, "Milliseconds"),
            ]
        )
        delivery.ack()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                if self._channel is None or self._channel.closed:
                    self._open()
                for delivery in self._queue.consume(
                    no_ack=False,
                    prefetch=self._settings.rabbit_prefetch_count,
                ):
                    if self._stop_event.is_set():
                        break
                    self._handle_delivery(delivery)
            except Exception as exc:  # noqa: BLE001
                if self._stop_event.is_set():
                    break
                logger.warning("conexão com RabbitMQ caiu: %s", exc)
                self._close()
                self._stop_event.wait(1.0)

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="telemetry-edge", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            if self._queue is not None:
                self._queue.stop_consuming()
        except Exception:  # noqa: BLE001
            logger.warning("falha ao parar consumo da fila do edge")
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self._close()

    def _close(self) -> None:
        try:
            if self._connection is not None:
                self._connection.close()
        except Exception:  # noqa: BLE001
            logger.warning("falha ao fechar conexão RabbitMQ")
        finally:
            self._connection = None
            self._channel = None
            self._queue = None
