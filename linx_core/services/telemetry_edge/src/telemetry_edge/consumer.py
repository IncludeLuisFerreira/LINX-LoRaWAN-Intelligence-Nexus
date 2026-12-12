"""Consumidor do stream agregado de telemetria (#367, G1).

O middleware publica cada envelope em um exchange topic por aplicação
(``linx.telemetry.{app_id}``) com routing key
``application.{app_id}.device.{dev_eui}.{event_type}``. Este módulo consome a
fila central (binding ``#``) e entrega ``(app_id, TelemetryItem)`` ao handler.

A decodificação e a declaração de topologia são funções puras/injetáveis para
serem testadas sem broker real.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any, Awaitable, Callable

from telemetry_edge import models
from telemetry_edge.config import Settings

logger = logging.getLogger(__name__)

Handler = Callable[[str, models.TelemetryItem], Awaitable[None]]

_ROUTING_KEY_PARTS = 5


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
    """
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


def declare_topology(
    amqp: Any,
    channel: Any,
    *,
    queue_name: str,
    exchanges: list[str],
    prefetch_count: int,
) -> Any:
    """Declara a fila central durável e a liga com ``#`` aos exchanges.

    A fila é durável e não auto-deletável: mensagens de telemetria não podem
    ser perdidas quando o consumidor reinicia. Retorna o objeto ``Queue``.
    """
    queue = amqp.Queue(channel, queue_name, durable=True, auto_delete=False)
    queue.declare()
    for exchange_name in exchanges:
        exchange = amqp.Exchange(
            channel,
            exchange_name,
            exchange_type="topic",
            durable=True,
        )
        exchange.declare()
        queue.bind(exchange, routing_key="#")
    return queue


class TelemetryConsumer:
    """Consome a fila central em thread dedicada e chama o handler async."""

    def __init__(
        self,
        settings: Settings,
        handler: Handler,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        amqp: Any | None = None,
        connection_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._handler = handler
        self._loop = loop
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
        """Declara a fila central; exposto para testes e para o startup."""
        self._queue = declare_topology(
            self._amqp,
            channel,
            queue_name=self._settings.central_queue_name,
            exchanges=self._settings.exchange_list,
            prefetch_count=self._settings.rabbit_prefetch_count,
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
            delivery.ack()
            return

        if self._loop is None:
            delivery.nack(requeue=True)
            return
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
            target=self._run, name="telemetry-central", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            if self._queue is not None:
                self._queue.stop_consuming()
        except Exception:  # noqa: BLE001
            logger.warning("falha ao parar consumo da fila central")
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
