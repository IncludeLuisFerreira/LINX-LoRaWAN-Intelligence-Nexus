"""Orquestra o ingest de uplinks MQTT para o RabbitMQ."""

import logging
import queue
import signal
import sys
import threading

from linx_shared.logging import configure_logging

from routing.backoff import total_backoff_seconds
from routing.config import settings
from routing.consumer import MqttConsumer
from routing.envelope import build_envelope, routing_key
from routing.publisher import RabbitPublisher

logger = logging.getLogger(__name__)

_RABBIT_ATTEMPT_TIMEOUT_SECONDS = 10.0


class IngestService:
    """Consome uplinks MQTT e publica envelopes no RabbitMQ."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue(maxsize=1000)
        self._stop_event = threading.Event()
        self._publisher_thread: threading.Thread | None = None
        self._join_timeout = (
            total_backoff_seconds(
                settings.rabbit_connect_max_attempts,
                settings.rabbit_connect_backoff_seconds,
                settings.rabbit_connect_backoff_max_seconds,
            )
            + settings.rabbit_connect_max_attempts
            * _RABBIT_ATTEMPT_TIMEOUT_SECONDS
            + 5.0
        )
        self.consumer = MqttConsumer(
            broker_host=settings.mqtt_broker_host,
            broker_port=settings.mqtt_broker_port,
            topic=settings.mqtt_topic,
            qos=settings.mqtt_qos,
            max_payload_bytes=settings.max_payload_bytes,
            out_queue=self._q,
            client_id=settings.mqtt_client_id,
            username=settings.mqtt_username,
            password=settings.mqtt_password,
            tls_enabled=settings.mqtt_tls_enabled,
            ca_cert=settings.mqtt_ca_cert,
            connect_max_attempts=settings.mqtt_connect_max_attempts,
            connect_backoff_seconds=settings.mqtt_connect_backoff_seconds,
            connect_backoff_max_seconds=(
                settings.mqtt_connect_backoff_max_seconds
            ),
            stop_event=self._stop_event,
        )
        self.publisher = RabbitPublisher(
            settings.rabbit_url,
            settings.rabbit_exchange_prefix,
            settings.rabbit_connect_max_attempts,
            settings.rabbit_connect_backoff_seconds,
            settings.rabbit_connect_backoff_max_seconds,
            audit_queue=settings.rabbit_audit_queue,
        )

    @property
    def stopped(self) -> bool:
        return self._stop_event.is_set()

    def _publisher_worker(self) -> None:
        while True:
            # Shutdown só encerra o worker depois de esvaziar o que já foi
            # lido do MQTT e enfileirado: enquanto houver itens, continua.
            if self._stop_event.is_set() and self._q.empty():
                return
            try:
                pending = self._q.get(timeout=1.0)
            except queue.Empty:
                continue
            # Sentinela colocada pelo stop(): acorda o get() para terminar.
            if pending is None:
                return
            uplink = pending.uplink
            try:
                key = routing_key(
                    uplink.app_id, uplink.dev_eui, uplink.event_type
                )
                if self.publisher.publish(key, build_envelope(uplink)):
                    self.consumer.ack(pending.mid, pending.qos)
                else:
                    logger.error(
                        "Publicação descartada após esgotar tentativas "
                        "para o dev_eui %s; mensagem MQTT não confirmada",
                        uplink.dev_eui,
                    )
            except Exception:
                logger.exception(
                    "Falha ao publicar uplink do dev_eui %s",
                    uplink.dev_eui,
                )

    def _start_publisher_thread(self) -> None:
        self._publisher_thread = threading.Thread(
            target=self._publisher_worker, name="publisher", daemon=True
        )
        self._publisher_thread.start()

    def start(self) -> bool:
        if self._stop_event.is_set():
            return False
        if not self.publisher.connect():
            return False
        if self._stop_event.is_set():
            self.publisher.close()
            return False
        self._start_publisher_thread()
        if not self.consumer.start():
            self._stop_event.set()
            return False
        return True

    def stop(self) -> None:
        # 1) Para de puxar novas leituras do broker MQTT.
        self.consumer.stop()
        # 2) Marca o serviço como encerrando; nenhum produtor novo deve
        #    enfileirar a partir daqui, então o worker drena o restante.
        self._stop_event.set()
        # 3) Sentinela acorda o worker depois que a fila já tiver sido
        #    esvaziada (itens reais são processados antes do None).
        try:
            self._q.put_nowait(None)
        except queue.Full:
            logger.warning(
                "Fila cheia no shutdown; worker drenará sem sentinela"
            )
        if self._publisher_thread is not None:
            self._publisher_thread.join(timeout=self._join_timeout)
            if self._publisher_thread.is_alive():
                logger.error(
                    "Thread publisher não terminou em %ss; conexão RabbitMQ "
                    "não será fechada para não ser usada em corrida",
                    self._join_timeout,
                )
                return
        self.publisher.close()


def main() -> None:  # pragma: no cover
    configure_logging("routing", fallback_to_text=True)
    service = IngestService()

    def _shutdown(signum, frame):
        logger.info("Sinal %s recebido; encerrando...", signum)
        service.stop()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    if not service.start():
        logger.error("Serviço não iniciou; saindo com código 1")
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()
