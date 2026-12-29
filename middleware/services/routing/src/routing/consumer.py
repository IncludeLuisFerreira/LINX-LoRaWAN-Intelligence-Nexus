import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any

import paho.mqtt.client as mqtt
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_ROUTING_CONSUMED,
    METRIC_ROUTING_REJECTED,
    SERVICE_ROUTING,
)

from routing.backoff import retry_delay
from routing.validation import ValidUplink, validate_message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingUplink:
    """Uplink validado aguardando confirmação de publicação.

    Carrega o ``mid``/``qos`` da mensagem MQTT original para que o ack só
    ocorra depois que o RabbitMQ confirmar a publicação. Enquanto o ack não
    acontece, o broker pode reentregar a mensagem (at-least-once).
    """

    uplink: ValidUplink
    mid: int
    qos: int


class MqttConsumer:
    """Consome uplinks MQTT, valida e enfileira os válidos.

    Usa ack manual (``manual_ack=True``) e sessão persistente
    (``clean_session=False``): o ack de uma mensagem só é dado pelo chamador
    após a publicação no RabbitMQ, e mensagens não confirmadas são
    reentregues pelo broker.
    """

    def __init__(
        self,
        *,
        broker_host: str,
        broker_port: int,
        topic: str,
        qos: int,
        max_payload_bytes: int,
        out_queue: queue.Queue,
        client_id: str = "linx-routing",
        username: str = "",
        password: str = "",
        tls_enabled: bool = False,
        ca_cert: str = "",
        connect_max_attempts: int = 5,
        connect_backoff_seconds: float = 1.0,
        connect_backoff_max_seconds: float = 30.0,
        stop_event: threading.Event | None = None,
        emitter: EmfEmitter | None = None,
    ) -> None:
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.topic = topic
        self.qos = qos
        self.max_payload_bytes = max_payload_bytes
        self.out_queue = out_queue
        self.client_id = client_id
        self.username = username
        self.password = password
        self.tls_enabled = tls_enabled
        self.ca_cert = ca_cert
        self.connect_max_attempts = connect_max_attempts
        self.connect_backoff_seconds = connect_backoff_seconds
        self.connect_backoff_max_seconds = connect_backoff_max_seconds
        self.stop_event = stop_event
        self.client: Any = None
        self._connection_failed = threading.Event()
        self._emitter = emitter or EmfEmitter(SERVICE_ROUTING)

    def _fail_connection(self, client, detail: str) -> None:
        """Encerra o loop do cliente: sem CONNACK não há uplink consumido."""
        logger.error("Falha fatal de conexão MQTT: %s", detail)
        self._connection_failed.set()
        if self.stop_event is not None:
            self.stop_event.set()
        try:
            client.disconnect()
        except Exception:
            logger.exception("Falha ao interromper o cliente MQTT")

    def on_connect(
        self, client, userdata, connect_flags, reason_code, properties=None
    ) -> None:
        if reason_code == 0:
            logger.info(
                "Conectado ao broker MQTT %s:%s",
                self.broker_host,
                self.broker_port,
            )
            client.subscribe(self.topic, qos=self.qos)
            logger.info("Inscrito no tópico %s (qos=%d)", self.topic, self.qos)
        else:
            self._fail_connection(client, f"CONNACK reason_code={reason_code}")

    def on_connect_fail(self, client, userdata) -> None:
        """Handshake/TCP falhou (p.ex. CA ou hostname divergentes)."""
        self._fail_connection(client, "handshake/TCP")

    def on_message(self, client, userdata, message) -> None:
        try:
            uplink = validate_message(
                message.topic,
                message.payload or b"",
                self.max_payload_bytes,
            )
        except Exception:
            self._emitter.emit_metric(METRIC_ROUTING_REJECTED, 1, "Count")
            logger.exception(
                "Falha ao validar mensagem MQTT do tópico %s",
                message.topic,
            )
            self.ack(message.mid, message.qos)
            return

        if uplink is None:
            # Mensagem descartada na validação: confirma para o broker não
            # reentregá-la indefinidamente (ack manual).
            self._emitter.emit_metric(METRIC_ROUTING_REJECTED, 1, "Count")
            self.ack(message.mid, message.qos)
            return

        pending = PendingUplink(
            uplink=uplink, mid=message.mid, qos=message.qos
        )
        try:
            self.out_queue.put_nowait(pending)
            self._emitter.with_context(app_id=uplink.app_id).emit_metric(
                METRIC_ROUTING_CONSUMED, 1, "Count"
            )
        except queue.Full:
            self._emitter.with_context(app_id=uplink.app_id).emit_metric(
                METRIC_ROUTING_REJECTED, 1, "Count"
            )
            logger.error(
                "Fila de uplinks cheia; descartado do tópico %s",
                message.topic,
            )
            self.ack(message.mid, message.qos)

    def ack(self, mid: int, qos: int) -> None:
        """Confirma a mensagem MQTT após a publicação no RabbitMQ."""
        try:
            self.client.ack(mid, qos)
        except Exception:
            logger.exception("Falha ao confirmar mensagem MQTT mid=%s", mid)

    def on_disconnect(
        self, client, userdata, disconnect_flags, reason_code, properties=None
    ) -> None:
        logger.info("Desconectado do broker MQTT: reason_code=%s", reason_code)

    def _connect(self) -> bool:
        for attempt in range(1, self.connect_max_attempts + 1):
            if self.stop_event is not None and self.stop_event.is_set():
                logger.info("Encerrando antes de conectar ao broker MQTT")
                return False
            try:
                self.client.connect(self.broker_host, self.broker_port)
                return True
            except (
                OSError,
                ValueError,
                mqtt.WebsocketConnectionError,
            ) as exc:
                logger.error(
                    "Falha ao conectar ao broker MQTT %s:%s "
                    "(tentativa %d/%d): %s",
                    self.broker_host,
                    self.broker_port,
                    attempt,
                    self.connect_max_attempts,
                    exc,
                )
                if attempt == self.connect_max_attempts:
                    logger.error(
                        "Não foi possível conectar ao broker após %d "
                        "tentativas; encerrando",
                        self.connect_max_attempts,
                    )
                    return False
                time.sleep(
                    retry_delay(
                        attempt,
                        self.connect_backoff_seconds,
                        self.connect_backoff_max_seconds,
                    )
                )
        return False

    def start(self) -> bool:
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.client_id,
            clean_session=False,
            manual_ack=True,
        )
        self.client.on_connect = self.on_connect
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_message = self.on_message
        self.client.on_disconnect = self.on_disconnect
        if self.tls_enabled:
            # TLS de servidor (#81); a CA self-signed do broker é passada pelo
            # compose. Sem ca_cert, caímos nas CAs do sistema.
            self.client.tls_set(ca_certs=self.ca_cert or None)
        if self.username:
            self.client.username_pw_set(self.username, self.password)
        if not self._connect():
            return False
        self.client.loop_forever()
        # CONNACK negado / handshake falho precisa derrubar o processo: sem
        # subscrição ativa o container ficaria "up" consumindo zero uplinks.
        return not self._connection_failed.is_set()

    def stop(self) -> None:
        if self.client is None:
            return
        try:
            self.client.disconnect()
            self.client.loop_stop()
        except Exception:
            logger.exception("Falha ao desconectar do broker MQTT")
