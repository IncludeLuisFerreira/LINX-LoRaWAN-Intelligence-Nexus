"""Consumer RabbitMQ com retry, DLQ por tenant e thread dedicada."""

import asyncio
import concurrent.futures
import json
import logging
import random
import threading
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from linx_shared.observability.emf import EmfEmitter, MetricSample
from linx_shared.observability.metrics import (
    METRIC_INGEST_DEAD_LETTERED,
    METRIC_INGEST_FAILED,
    METRIC_INGEST_LATENCY,
    METRIC_INGEST_PROCESSED,
    METRIC_INGEST_REJECTED,
    METRIC_INGEST_RETRIES,
    SERVICE_TELEMETRY_CONSUMER,
)

from telemetry_consumer import pika_compat as amqp
from telemetry_consumer.config import ConsumerSettings

logger = logging.getLogger(__name__)

REQUIRED_FIELDS = (
    "app_id",
    "dev_eui",
    "event_type",
    "payload",
    "timestamp",
)

# Vocabulário canônico (#376) -> event_type usado no store/contratos.
CANONICAL_EVENT_TYPES = {"uplink": "up", "join": "join", "status": "status"}


def parse_canonical_routing_key(routing_key: str) -> str:
    """Extrai o ``app_id`` de ``tenant.{app_id}.canonical``."""
    parts = (routing_key or "").split(".")
    if len(parts) != 3 or parts[0] != "tenant" or parts[2] != "canonical":
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    if not parts[1]:
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    return parts[1]


def parse_canonical_envelope(
    routing_key: str, data: dict[str, Any]
) -> dict[str, Any] | None:
    """Converte ``CanonicalUplinkEvent`` no envelope padrão de ingestão.

    Mantém o mesmo contrato consumido pelo handler/store do tenant. Qualquer
    desvio do schema canônico rejeita a mensagem (retorna ``None``).
    """
    try:
        app_id = parse_canonical_routing_key(routing_key)
    except ValueError:
        return None
    if str(data.get("app_id") or "") != app_id:
        return None

    event = data.get("event")
    if not isinstance(event, str) or event not in CANONICAL_EVENT_TYPES:
        return None
    event_type = CANONICAL_EVENT_TYPES[event]

    dev_eui = data.get("dev_eui")
    if not isinstance(dev_eui, str) or not dev_eui:
        return None

    payload_raw = data.get("payload_raw")
    if not isinstance(payload_raw, str):
        return None

    decoded = data.get("decoded")
    if decoded is not None and not isinstance(decoded, dict):
        return None

    radio = data.get("radio")
    rssi: int | None = None
    snr: float | None = None
    if radio is not None:
        if not isinstance(radio, dict):
            return None
        rssi = radio.get("rssi")
        snr = radio.get("snr")
        if rssi is not None and (
            isinstance(rssi, bool) or not isinstance(rssi, int)
        ):
            return None
        if snr is not None and (
            isinstance(snr, bool) or not isinstance(snr, (int, float))
        ):
            return None

    provider = data.get("provider")
    if not isinstance(provider, str) or not provider:
        return None
    network_connection_id = data.get("network_connection_id")
    if not isinstance(network_connection_id, str) or not (
        network_connection_id
    ):
        return None

    timestamp = data.get("timestamp")
    if not isinstance(timestamp, str) or not timestamp:
        return None
    try:
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None

    payload: dict[str, Any] = dict(decoded) if decoded else {}
    payload["payload_raw"] = payload_raw
    payload["provider"] = provider
    payload["network_connection_id"] = network_connection_id

    envelope: dict[str, Any] = {
        "app_id": app_id,
        "dev_eui": dev_eui,
        "event_type": event_type,
        "payload": payload,
        "timestamp": timestamp,
        "rssi": rssi,
        "snr": snr,
    }
    if data.get("event_id") is not None:
        envelope["envelope_id"] = str(data["event_id"])
    return envelope


def _retry_delay(
    attempt: int, base_seconds: float, max_seconds: float
) -> float:
    """Atraso exponencial com jitter completo, limitado por ``max_seconds``."""
    if base_seconds <= 0:
        return 0.0
    ceiling = min(max_seconds, base_seconds * (2 ** (attempt - 1)))
    return random.uniform(0, ceiling)


class RabbitConsumer:
    """Consome telemetria de uma fila por tenant.

    Mensagens validas sao entregues ao handler assincrono com retry; em
    falha definitiva ou payload invalido, o corpo bruto vai para a DLQ. A
    mensagem original so recebe ``ack`` apos sucesso ou confirmacao da DLQ.
    """

    def __init__(
        self,
        settings: ConsumerSettings,
        loop: asyncio.AbstractEventLoop | None,
        handler: Callable[[dict[str, Any]], Awaitable[bool]],
        channel: Any = None,
        emitter: EmfEmitter | None = None,
    ) -> None:
        self._settings = settings
        self._loop = loop
        self._handler = handler
        self._channel = channel
        self._emitter = emitter or EmfEmitter(
            SERVICE_TELEMETRY_CONSUMER,
            app_id=settings.app_id,
            tenant_id=settings.tenant_id or None,
        )
        self._connection: Any = None
        self._exchange: Any = None
        self._queue: Any = None
        self._canonical_exchange: Any = None
        self._canonical_queue: Any = None
        self._dlx: Any = None
        self._dlq: Any = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._processed = 0
        self._failed = 0
        self._dead_lettered = 0
        self._reconnects = 0
        self._last_processed_at: str | None = None
        self._last_error: str | None = None

    def health(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "rabbitmq_connected": self._is_connected(),
                "processed": self._processed,
                "failed": self._failed,
                "dead_lettered": self._dead_lettered,
                "reconnects": self._reconnects,
                "last_processed_at": self._last_processed_at,
                "last_error": self._last_error,
            }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="telemetry-consumer",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        for queue in (self._queue, self._canonical_queue):
            if queue is None:
                continue
            try:
                queue.stop_consuming()
            except Exception as exc:  # noqa: BLE001
                logger.warning("erro ao parar consumo: %s", exc)
        self.close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _open(self) -> None:
        self._connection = amqp.Connection(self._settings.rabbit_url)
        self._channel = self._connection.channel()
        self._exchange = amqp.Exchange(
            self._channel,
            self._settings.rabbit_exchange,
            exchange_type="topic",
            durable=True,
        )
        self._exchange.declare()
        self._queue = amqp.Queue(
            self._channel,
            self._settings.queue_name,
            durable=True,
            auto_delete=False,
        )
        self._queue.declare()
        self._queue.bind(
            self._exchange, routing_key=self._settings.binding_key
        )
        self._canonical_exchange = amqp.Exchange(
            self._channel,
            self._settings.canonical_exchange_name,
            exchange_type="topic",
            durable=True,
        )
        self._canonical_exchange.declare()
        self._canonical_queue = amqp.Queue(
            self._channel,
            self._settings.canonical_queue_name,
            durable=True,
            auto_delete=False,
        )
        self._canonical_queue.declare()
        self._canonical_queue.bind(
            self._canonical_exchange,
            routing_key=self._settings.canonical_binding_key,
        )
        self._dlx = amqp.Exchange(
            self._channel,
            self._settings.dead_letter_exchange_name,
            exchange_type="direct",
            durable=True,
        )
        self._dlx.declare()
        self._dlq = amqp.Queue(
            self._channel,
            self._settings.dead_letter_queue_name,
            durable=True,
            auto_delete=False,
        )
        self._dlq.declare()
        self._dlq.bind(
            self._dlx,
            routing_key=self._settings.dead_letter_queue_name,
        )
        self._channel.enable_publisher_confirms()

    def _is_connected(self) -> bool:
        if self._connection is None or self._channel is None:
            return False
        if getattr(self._connection, "closed", False) is True:
            return False
        if getattr(self._channel, "closed", False) is True:
            return False
        return True

    @staticmethod
    def _is_access_refused(exc: Exception) -> bool:
        """Detecta falha de credencial/permissão (AMQP ACCESS_REFUSED)."""
        if getattr(exc, "reply_code", None) == 403:
            return True
        message = str(exc).lower()
        return "access_refused" in message or "access refused" in message

    def connect(self) -> bool:
        max_attempts = self._settings.rabbit_connect_max_attempts
        for attempt in range(1, max_attempts + 1):
            try:
                self._open()
                return True
            except Exception as exc:  # noqa: BLE001
                if self._is_access_refused(exc):
                    logger.error(
                        "acesso negado ao RabbitMQ "
                        "(credencial/permissão do tenant %s): %s",
                        self._settings.app_id,
                        exc,
                    )
                    self._set_error(f"acesso negado: {exc}")
                else:
                    logger.warning(
                        "falha ao conectar ao RabbitMQ (tentativa %d/%d): %s",
                        attempt,
                        max_attempts,
                        exc,
                    )
                self.close()
                if attempt < max_attempts:
                    if self._stop_event.wait(
                        self._settings.rabbit_connect_backoff_seconds
                    ):
                        return False
        logger.error(
            "não foi possível conectar ao RabbitMQ após %d tentativas",
            max_attempts,
        )
        return False

    def close(self) -> None:
        try:
            if self._connection is not None:
                self._connection.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("erro ao fechar conexão RabbitMQ: %s", exc)
        finally:
            self._connection = None
            self._exchange = None
            self._queue = None
            self._canonical_exchange = None
            self._canonical_queue = None
            self._dlx = None
            self._dlq = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                if not self._is_connected():
                    self.close()
                    if not self.connect():
                        self._record_reconnect("falha ao conectar")
                        continue
                queues = [
                    queue
                    for queue in (self._queue, self._canonical_queue)
                    if queue is not None
                ]
                if not queues:
                    continue
                for message in self._consume(queues):
                    if self._stop_event.is_set():
                        break
                    self._handle_message(message)
            except Exception as exc:  # noqa: BLE001
                if self._stop_event.is_set():
                    break
                logger.warning("conexão com RabbitMQ perdida: %s", exc)
                self._record_reconnect(str(exc))
                self.close()
                self._stop_event.wait(
                    self._settings.rabbit_connect_backoff_seconds
                )

    def _consume(self, queues: list[Any]) -> Any:
        if len(queues) == 1:
            return queues[0].consume(
                no_ack=False,
                prefetch=self._settings.rabbit_prefetch_count,
            )
        return amqp.consume_many(
            queues,
            no_ack=False,
            prefetch=self._settings.rabbit_prefetch_count,
        )

    def _handle_message(self, message: Any) -> None:
        raw_body = message.body
        method = getattr(message, "_method", None)
        routing_key = getattr(method, "routing_key", None)
        envelope = self._parse(raw_body, routing_key)
        if envelope is None:
            logger.warning("payload inválido; enviando para a DLQ")
            self._emitter.emit_metric(METRIC_INGEST_REJECTED, 1, "Count")
            if self._dead_letter(raw_body, "payload inválido"):
                self._record_dead_letter("payload inválido")
                self._emitter.emit_metric(METRIC_INGEST_FAILED, 1, "Count")
                self._emitter.emit_metric(
                    METRIC_INGEST_DEAD_LETTERED, 1, "Count"
                )
                message.ack()
            return
        started = time.monotonic()
        try:
            self._process_with_retry(envelope)
        except Exception as exc:  # noqa: BLE001
            logger.error("processamento esgotou retries: %s", exc)
            self._emitter.emit_metric(METRIC_INGEST_FAILED, 1, "Count")
            if self._dead_letter(raw_body, str(exc)):
                self._record_dead_letter(str(exc))
                self._emitter.emit_metric(
                    METRIC_INGEST_DEAD_LETTERED, 1, "Count"
                )
                message.ack()
            return
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        self._record_processed()
        self._emitter.emit(
            [
                MetricSample(METRIC_INGEST_PROCESSED, 1, "Count"),
                MetricSample(
                    METRIC_INGEST_LATENCY, elapsed_ms, "Milliseconds"
                ),
            ]
        )
        message.ack()

    def _parse(
        self, raw_body: Any, routing_key: str | None = None
    ) -> dict[str, Any] | None:
        try:
            data = json.loads(raw_body)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        if routing_key and routing_key.split(".", 1)[0] == "tenant":
            return parse_canonical_envelope(routing_key, data)
        if any(field not in data for field in REQUIRED_FIELDS):
            return None
        return data

    def _process_with_retry(self, envelope: dict[str, Any]) -> Any:
        total_attempts = 1 + max(0, self._settings.consumer_max_retries)
        last_exc: Exception | None = None
        for attempt in range(1, total_attempts + 1):
            try:
                return self._call_handler(envelope)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                logger.warning(
                    "falha ao processar mensagem (tentativa %d/%d): %s",
                    attempt,
                    total_attempts,
                    exc,
                )
                if attempt < total_attempts:
                    self._emitter.emit_metric(
                        METRIC_INGEST_RETRIES, 1, "Count"
                    )
                    time.sleep(
                        _retry_delay(
                            attempt,
                            self._settings.consumer_retry_backoff_seconds,
                            self._settings.consumer_retry_backoff_max_seconds,
                        )
                    )
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("handler falhou sem exceção")

    def _call_handler(self, envelope: dict[str, Any]) -> Any:
        async def invoke() -> Any:
            return await self._handler(envelope)

        coroutine = invoke()
        if self._loop is None:
            return asyncio.run(coroutine)
        try:
            future: concurrent.futures.Future[Any] = (
                asyncio.run_coroutine_threadsafe(coroutine, self._loop)
            )
        except Exception:
            coroutine.close()
            raise
        return future.result(
            timeout=self._settings.consumer_handler_timeout_seconds
        )

    def _dead_letter(self, raw_body: Any, reason: str) -> bool:
        """Publica o corpo na DLQ. Retorna True so apos confirmacao.

        Sem canal ou com publicacao nao confirmada, retorna False para que a
        mensagem original permaneca sem ack e seja reentregue.
        """
        channel = self._channel
        if channel is None:
            self._set_error(f"DLQ indisponível: {reason}")
            return False
        routing_key = self._settings.dead_letter_queue_name
        dlx = self._settings.dead_letter_exchange_name
        try:
            if hasattr(channel, "basic_publish"):
                result = channel.basic_publish(raw_body, dlx, routing_key)
            else:
                message = amqp.Message(
                    channel,
                    raw_body,
                    properties={
                        "content_type": "application/json",
                        "delivery_mode": 2,
                    },
                )
                result = message.publish(dlx, routing_key)
        except Exception as exc:  # noqa: BLE001
            logger.error("falha ao publicar na DLQ: %s", exc)
            self._set_error(str(exc))
            return False
        if result is False:
            self._set_error(f"publicação na DLQ nao confirmada: {reason}")
            logger.error("publicação na DLQ nao confirmada: %s", reason)
            return False
        return True

    def _record_processed(self) -> None:
        with self._state_lock:
            self._processed += 1
            self._last_processed_at = datetime.now(timezone.utc).isoformat()
            self._last_error = None

    def _record_dead_letter(self, reason: str) -> None:
        with self._state_lock:
            self._failed += 1
            self._dead_lettered += 1
            self._last_error = reason

    def _record_reconnect(self, reason: str) -> None:
        with self._state_lock:
            self._reconnects += 1
            self._last_error = reason

    def _set_error(self, reason: str) -> None:
        with self._state_lock:
            self._last_error = reason
