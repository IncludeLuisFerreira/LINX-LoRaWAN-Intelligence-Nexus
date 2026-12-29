"""Entrega de webhooks com assinatura HMAC e retry (H1, #367).

O envelope é assinado no padrão Stripe: ``X-Linx-Signature: t=<unix>,
v1=<hmac>`` com ``v1 = HMAC-SHA256(secret, t + "." + corpo)``. A entrega é
idempotente por ``(webhook_id, event_id)``: um evento já entregue com sucesso
não é reenviado e a mesma linha de ``webhook_deliveries`` é atualizada nas
tentativas de retry.

Falhas de rede/HTTP nunca propagam para o chamador. O stream e o fan-out
continuam funcionando mesmo quando um integrador está indisponível.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.observability.emf import EmfEmitter, MetricSample
from linx_shared.observability.metrics import (
    METRIC_WEBHOOK_DEAD_LETTERED,
    METRIC_WEBHOOK_DELIVERED,
    METRIC_WEBHOOK_FAILED,
    METRIC_WEBHOOK_LATENCY,
    SERVICE_TELEMETRY_EDGE,
)
from linx_shared.security.egress import (
    OutboundURLError,
    validate_outbound_url,
)

from telemetry_edge.egress import safe_async_client

logger = logging.getLogger(__name__)

# Backoff exponencial da spec §4.8: 5s, 25s, 2m, 10m, 30m, 1h...
# O último valor só é usado se MAX_ATTEMPTS for aumentado no futuro.
BACKOFF_SCHEDULE: tuple[int, ...] = (
    5,
    25,
    120,
    600,
    1800,
    3600,
    7200,
    14400,
)
MAX_ATTEMPTS = 8
MAX_ERROR_LENGTH = 512
DELIVERY_NAMESPACE = uuid.UUID("8f8f7a1e-6b1f-4f4e-9a5e-8c7d6e5f4a3b")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_secret_bytes(secret: bytes | str) -> bytes:
    if isinstance(secret, bytes):
        return secret
    return secret.encode("utf-8")


def _hmac_hex(secret: bytes | str, timestamp: int, body: bytes) -> str:
    return hmac.new(
        _as_secret_bytes(secret),
        f"{timestamp}.".encode("utf-8") + body,
        hashlib.sha256,
    ).hexdigest()


def sign_payload(
    secret: bytes | str,
    timestamp: int,
    body: bytes,
    *,
    key_id: str = "default",
    previous_secret: bytes | str | None = None,
) -> str:
    """Monta ``t=<t>,key_id=<id>,v1=<atual>[,v2=<anterior>]``.

    ``v1`` assina com o segredo atual; ``v2`` só é incluído durante a janela
    de rotação (segredo anterior fornecido pelo chamador).
    """
    digest = _hmac_hex(secret, timestamp, body)
    header = f"t={timestamp},key_id={key_id},v1={digest}"
    if previous_secret is not None:
        old = _hmac_hex(previous_secret, timestamp, body)
        header += f",v2={old}"
    return header


def parse_signature(header: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for part in (header or "").split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            parts[key.strip()] = value.strip()
    return parts


def verify_signature(
    secret: bytes | str | list[bytes | str] | tuple[bytes | str, ...],
    raw_body: bytes,
    header: str,
    *,
    now: datetime | None = None,
    tolerance: int = 300,
    key_id: str | None = None,
) -> bool:
    """Verifica ``v1``/``v2`` em tempo constante e rejeita relógio skew."""
    parts = parse_signature(header)
    try:
        timestamp = int(parts.get("t", "0"))
    except ValueError:
        return False
    reference = int((now or utcnow()).timestamp())
    if timestamp <= 0 or abs(reference - timestamp) > tolerance:
        return False
    if key_id is not None and parts.get("key_id") != key_id:
        return False
    candidates = [parts.get("v1", ""), parts.get("v2", "")]
    if not any(candidates):
        return False
    secrets_list = (
        list(secret) if isinstance(secret, (list, tuple)) else [secret]
    )
    valid = False
    for candidate_secret in secrets_list:
        expected = _hmac_hex(candidate_secret, timestamp, raw_body)
        for candidate in candidates:
            if candidate and hmac.compare_digest(expected, candidate):
                valid = True
    return valid


def encode_payload(payload: dict[str, Any]) -> bytes:
    """Serializa o envelope uma única vez; os mesmos bytes são assinados."""
    return json.dumps(
        payload,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def delivery_uuid(webhook_id: uuid.UUID, event_id: uuid.UUID) -> uuid.UUID:
    """Id estável por (endpoint, evento), inclusive entre retries."""
    return uuid.uuid5(
        DELIVERY_NAMESPACE,
        f"linx:webhook:{webhook_id}:{event_id}",
    )


def endpoint_accepts(endpoint: WebhookEndpoint, event_type: str) -> bool:
    """Aplica ``enabled`` e a allowlist ``events`` do endpoint."""
    if not endpoint.enabled:
        return False
    events = endpoint.events or []
    return "*" in events or event_type in events


@dataclass
class DeliveryRecord:
    """Estado de entrega independente do ORM, usado pelo repositório."""

    id: int | None
    webhook_id: uuid.UUID
    application_id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    status: str = "pending"
    attempts: int = 0
    last_status_code: int | None = None
    last_error: str | None = None
    next_attempt_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime | None = None
    payload: dict[str, Any] | None = None
    replay_id: uuid.UUID | None = None
    replay_of_id: int | None = None
    replay_idempotency_key: str | None = None


class DeliveryRepository(Protocol):
    """Persistência de ``webhook_deliveries`` no banco local do tenant."""

    async def find(
        self,
        webhook_id: uuid.UUID,
        event_id: uuid.UUID,
    ) -> DeliveryRecord | None:
        """Retorna a entrega existente para idempotência."""

    async def save(self, record: DeliveryRecord) -> DeliveryRecord:
        """Insere ou atualiza o registro e devolve o estado persistido."""


class WebhookDeliveryService:
    """Executa uma tentativa de entrega e agenda o retry quando falha."""

    def __init__(
        self,
        repository: DeliveryRepository,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
        backoff: tuple[int, ...] = BACKOFF_SCHEDULE,
        max_attempts: int = MAX_ATTEMPTS,
        now_factory=utcnow,
        emitter: EmfEmitter | None = None,
        usage_reporter: Any | None = None,
    ) -> None:
        self._repository = repository
        self._client = safe_async_client(
            transport=transport,
            timeout=timeout,
        )
        self._backoff = backoff
        self._max_attempts = max_attempts
        self._now = now_factory
        self._emitter = emitter or EmfEmitter(SERVICE_TELEMETRY_EDGE)
        self._usage_reporter = usage_reporter

    async def _report_delivery_created(self, record: DeliveryRecord) -> None:
        reporter = self._usage_reporter
        if reporter is None:
            return
        try:
            await reporter.report_delivery_created(
                application_id=record.application_id,
                webhook_id=record.webhook_id,
                event_id=record.event_id,
            )
        except Exception as exc:  # noqa: BLE001 - callback best-effort
            logger.warning(
                "falha ao reportar uso de webhook application_id=%s "
                "webhook_id=%s error=%s",
                record.application_id,
                record.webhook_id,
                type(exc).__name__,
            )

    def _emitter_for(self, application_id: Any) -> EmfEmitter:
        app_id = str(application_id)
        if self._emitter.app_id == app_id:
            return self._emitter
        return self._emitter.with_context(app_id=app_id)

    async def close(self) -> None:
        await self._client.aclose()

    async def mark_dead(
        self,
        webhook_id: uuid.UUID,
        event_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> DeliveryRecord | None:
        """Encerra uma entrega pendente como ``dead`` (ex.: endpoint removido).

        Entregas já finalizadas (``success``/``dead``) são devolvidas intactas.
        """
        record = await self._repository.find(webhook_id, event_id)
        if record is None or record.status in ("success", "dead"):
            return record
        record.status = "dead"
        record.next_attempt_at = None
        record.completed_at = now or self._now()
        logger.warning(
            "entrega marcada dead sem retry webhook_id=%s event_id=%s",
            webhook_id,
            event_id,
        )
        saved = await self._repository.save(record)
        self._emitter_for(record.application_id).emit_metric(
            METRIC_WEBHOOK_DEAD_LETTERED, 1, "Count"
        )
        return saved

    async def deliver(
        self,
        endpoint: WebhookEndpoint,
        event_id: uuid.UUID | str,
        event_type: str,
        payload: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> DeliveryRecord | None:
        """Tenta entregar o evento ao endpoint.

        Retorna ``None`` quando o endpoint está desabilitado ou não assina o
        tipo de evento. Caso contrário devolve o estado persistido, mesmo em
        falha (não levanta exceção para não interromper o stream).
        """
        event_id = uuid.UUID(str(event_id))
        if not endpoint_accepts(endpoint, event_type):
            return None

        reference = now or self._now()
        record = await self._repository.find(endpoint.id, event_id)
        if record is not None:
            if record.status in ("success", "dead"):
                return record
            if (
                record.next_attempt_at is not None
                and reference < record.next_attempt_at
            ):
                return record
            if record.payload is None:
                record.payload = payload
        else:
            record = DeliveryRecord(
                id=None,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                created_at=reference,
                payload=payload,
            )
            record = await self._repository.save(record)
            # Conta apenas a entrega criada; retries atualizam a mesma linha
            # e não passam por este ramo.
            await self._report_delivery_created(record)

        attempt_number = record.attempts + 1
        body = encode_payload(payload)
        timestamp = int(reference.timestamp())
        secret_key_id = getattr(endpoint, "secret_key_id", None) or "default"
        previous = getattr(endpoint, "previous_secret", None)
        prev_expires = getattr(endpoint, "previous_secret_expires_at", None)
        if previous is not None and (
            prev_expires is None or reference < prev_expires
        ):
            previous_secret: bytes | str | None = previous
        else:
            previous_secret = None
        delivery_id = str(delivery_uuid(endpoint.id, event_id))
        headers = {
            "Content-Type": "application/json",
            "X-Linx-Signature": sign_payload(
                endpoint.secret,
                timestamp,
                body,
                key_id=str(secret_key_id),
                previous_secret=previous_secret,
            ),
            "X-Linx-Event": event_type,
            "X-Linx-Event-Id": str(event_id),
            "X-Linx-Delivery-Id": delivery_id,
            "X-Linx-Delivery": delivery_id,
            "X-Linx-Attempt": str(attempt_number),
        }

        status_code: int | None = None
        error: str | None = None
        started = time.monotonic()
        try:
            validate_outbound_url(endpoint.url)
        except OutboundURLError as exc:
            error = f"blocked destination: {exc}"
            logger.warning(
                "webhook bloqueado por política de egresso webhook_id=%s "
                "event_id=%s erro=%s",
                endpoint.id,
                event_id,
                error,
            )
        else:
            try:
                response = await self._client.post(
                    endpoint.url,
                    content=body,
                    headers=headers,
                )
                status_code = response.status_code
                if 200 <= status_code < 300:
                    record.status = "success"
                    record.attempts += 1
                    record.last_status_code = status_code
                    record.last_error = None
                    record.next_attempt_at = None
                    record.completed_at = reference
                    saved = await self._repository.save(record)
                    elapsed_ms = max(
                        0.0, (time.monotonic() - started) * 1000.0
                    )
                    self._emitter_for(record.application_id).emit(
                        [
                            MetricSample(METRIC_WEBHOOK_DELIVERED, 1, "Count"),
                            MetricSample(
                                METRIC_WEBHOOK_LATENCY,
                                elapsed_ms,
                                "Milliseconds",
                            ),
                        ]
                    )
                    return saved
                error = f"HTTP {status_code}"
            except Exception as exc:  # noqa: BLE001
                error = f"{exc.__class__.__name__}: {exc}"
                logger.warning(
                    "falha de rede ao entregar webhook webhook_id=%s "
                    "event_id=%s erro=%s",
                    endpoint.id,
                    event_id,
                    error,
                )

        record.attempts += 1
        record.last_status_code = status_code
        record.last_error = (error or "erro desconhecido")[:MAX_ERROR_LENGTH]
        retryable = (
            status_code is None
            or status_code in (408, 429)
            or (status_code >= 500)
        )
        if not retryable or record.attempts >= self._max_attempts:
            record.status = "dead"
            record.next_attempt_at = None
            record.completed_at = reference
            logger.error(
                "webhook marcado dead webhook_id=%s event_id=%s "
                "attempts=%s retryable=%s",
                endpoint.id,
                event_id,
                record.attempts,
                retryable,
            )
        else:
            record.status = "failed"
            index = min(record.attempts - 1, len(self._backoff) - 1)
            record.next_attempt_at = reference + timedelta(
                seconds=self._backoff[index]
            )
        saved = await self._repository.save(record)
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        emitter = self._emitter_for(record.application_id)
        emitter.emit(
            [
                MetricSample(METRIC_WEBHOOK_FAILED, 1, "Count"),
                MetricSample(
                    METRIC_WEBHOOK_LATENCY, elapsed_ms, "Milliseconds"
                ),
            ]
        )
        if record.status == "dead":
            emitter.emit_metric(METRIC_WEBHOOK_DEAD_LETTERED, 1, "Count")
        return saved


async def deliver(
    endpoint: WebhookEndpoint,
    event_id: uuid.UUID | str,
    event_type: str,
    payload: dict[str, Any],
    *,
    repository: DeliveryRepository,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
    timeout: float = 10.0,
) -> DeliveryRecord | None:
    """Conveniência para uma entrega avulsa com repositório explícito."""
    service = WebhookDeliveryService(
        repository,
        transport=transport,
        timeout=timeout,
    )
    try:
        return await service.deliver(
            endpoint,
            event_id,
            event_type,
            payload,
            now=now,
        )
    finally:
        await service.close()
