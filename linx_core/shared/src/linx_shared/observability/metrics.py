"""Catálogo de métricas operacionais (EMF/CloudWatch).

O namespace ``LINX/Application`` agrupa métricas de ingestão, roteamento, edge,
stream, webhooks e filas. As únicas dimensões permitidas são ``Service``,
``TenantId`` e ``AppId``; nunca inclua device/EUI/webhook/delivery/connection/
queue/URL/erro/mensagem em dimensões.

O helper EMF publica automaticamente um agregado sem ``TenantId``/``AppId``
(dimensão somente ``Service``) para que alarmes públicos não dependam de uma
métrica por tenant. Alarmes por tenant devem usar metric math/SEARCH no
dashboard operacional, nunca uma dimensão fixa de tenant.
"""

from __future__ import annotations

from dataclasses import dataclass

METRIC_INGEST_PROCESSED = "IngestProcessed"
METRIC_INGEST_FAILED = "IngestFailed"
METRIC_INGEST_DEAD_LETTERED = "IngestDeadLettered"
METRIC_INGEST_REJECTED = "IngestRejected"
METRIC_INGEST_RETRIES = "IngestRetries"
METRIC_INGEST_LATENCY = "IngestLatency"

METRIC_ROUTING_CONSUMED = "RoutingConsumed"
METRIC_ROUTING_PUBLISHED = "RoutingPublished"
METRIC_ROUTING_FAILED = "RoutingFailed"
METRIC_ROUTING_REJECTED = "RoutingRejected"
METRIC_ROUTING_LATENCY = "RoutingLatency"

METRIC_EDGE_CONSUMED = "EdgeConsumed"
METRIC_EDGE_REJECTED = "EdgeRejected"
METRIC_EDGE_LATENCY = "EdgeLatency"
METRIC_EDGE_CROSS_TENANT_DROPPED = "EdgeCrossTenantDropped"
METRIC_EDGE_FANOUT_ERRORS = "EdgeFanoutErrors"

METRIC_STREAM_PUBLISHED = "StreamPublished"
METRIC_STREAM_EVENTS_SENT = "StreamEventsSent"
METRIC_STREAM_GAPS = "StreamGaps"
METRIC_STREAM_CONNECTIONS_OPENED = "StreamConnectionsOpened"
METRIC_STREAM_CONNECTIONS_CLOSED = "StreamConnectionsClosed"
METRIC_STREAM_ACTIVE_CONNECTIONS = "StreamActiveConnections"

METRIC_WEBHOOK_DELIVERED = "WebhookDelivered"
METRIC_WEBHOOK_FAILED = "WebhookFailed"
METRIC_WEBHOOK_DEAD_LETTERED = "WebhookDeadLettered"
METRIC_WEBHOOK_RETRY_SCHEDULED = "WebhookRetryScheduled"
METRIC_WEBHOOK_LATENCY = "WebhookLatency"
METRIC_WEBHOOK_QUEUE_ENQUEUED = "WebhookQueueEnqueued"
METRIC_WEBHOOK_QUEUE_TRIMMED = "WebhookQueueTrimmed"

METRIC_USAGE_DEVICES = "UsageDevices"
METRIC_USAGE_UPLINKS = "UsageUplinks"
METRIC_USAGE_DOWNLINKS = "UsageDownlinks"
METRIC_USAGE_BYTES_UPLINK = "UsageBytesUplink"
METRIC_USAGE_BYTES_DOWNLINK = "UsageBytesDownlink"
METRIC_USAGE_STORAGE_BYTES = "UsageStorageBytes"
METRIC_USAGE_API_REQUESTS = "UsageApiRequests"
METRIC_USAGE_WEBHOOK_DELIVERIES = "UsageWebhookDeliveries"
METRIC_USAGE_WRITE_FAILED = "UsageWriteFailed"

METRIC_QUEUE_DEPTH = "QueueDepth"
METRIC_QUEUE_READY = "QueueReady"
METRIC_QUEUE_UNACKED = "QueueUnacked"
METRIC_QUEUE_LAG = "QueueLag"

SERVICE_CONTROL_API = "control-api"
SERVICE_TELEMETRY_CONSUMER = "telemetry-consumer"
SERVICE_TELEMETRY_EDGE = "telemetry-edge"
SERVICE_ROUTING = "routing"


@dataclass(frozen=True)
class MetricSpec:
    """Metadados de uma métrica do catálogo operacional."""

    name: str
    unit: str
    description: str
    services: tuple[str, ...]
    aggregation: str = "Sum"


METRIC_CATALOG: dict[str, MetricSpec] = {
    METRIC_INGEST_PROCESSED: MetricSpec(
        METRIC_INGEST_PROCESSED,
        "Count",
        "Mensagens de telemetria processadas com sucesso.",
        (SERVICE_TELEMETRY_CONSUMER,),
    ),
    METRIC_INGEST_FAILED: MetricSpec(
        METRIC_INGEST_FAILED,
        "Count",
        "Falhas definitivas de processamento de telemetria.",
        (SERVICE_TELEMETRY_CONSUMER,),
    ),
    METRIC_INGEST_DEAD_LETTERED: MetricSpec(
        METRIC_INGEST_DEAD_LETTERED,
        "Count",
        "Mensagens enviadas para a DLQ do tenant.",
        (SERVICE_TELEMETRY_CONSUMER,),
    ),
    METRIC_INGEST_REJECTED: MetricSpec(
        METRIC_INGEST_REJECTED,
        "Count",
        "Mensagens rejeitadas por validação na ingestão.",
        (SERVICE_TELEMETRY_CONSUMER,),
    ),
    METRIC_INGEST_RETRIES: MetricSpec(
        METRIC_INGEST_RETRIES,
        "Count",
        "Tentativas de retry de processamento na ingestão.",
        (SERVICE_TELEMETRY_CONSUMER,),
    ),
    METRIC_INGEST_LATENCY: MetricSpec(
        METRIC_INGEST_LATENCY,
        "Milliseconds",
        "Latência de processamento de telemetria (wall clock do handler).",
        (SERVICE_TELEMETRY_CONSUMER,),
        "Average",
    ),
    METRIC_ROUTING_CONSUMED: MetricSpec(
        METRIC_ROUTING_CONSUMED,
        "Count",
        "Uplinks MQTT válidos recebidos pelo roteamento.",
        (SERVICE_ROUTING,),
    ),
    METRIC_ROUTING_PUBLISHED: MetricSpec(
        METRIC_ROUTING_PUBLISHED,
        "Count",
        "Envelopes publicados no RabbitMQ com confirmação.",
        (SERVICE_ROUTING,),
    ),
    METRIC_ROUTING_FAILED: MetricSpec(
        METRIC_ROUTING_FAILED,
        "Count",
        "Falhas definitivas de publicação no RabbitMQ.",
        (SERVICE_ROUTING,),
    ),
    METRIC_ROUTING_REJECTED: MetricSpec(
        METRIC_ROUTING_REJECTED,
        "Count",
        "Mensagens MQTT inválidas/descartadas no roteamento.",
        (SERVICE_ROUTING,),
    ),
    METRIC_ROUTING_LATENCY: MetricSpec(
        METRIC_ROUTING_LATENCY,
        "Milliseconds",
        "Latência de validação + publicação no roteamento.",
        (SERVICE_ROUTING,),
        "Average",
    ),
    METRIC_EDGE_CONSUMED: MetricSpec(
        METRIC_EDGE_CONSUMED,
        "Count",
        "Eventos consumidos pelo edge do tenant.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_EDGE_REJECTED: MetricSpec(
        METRIC_EDGE_REJECTED,
        "Count",
        "Eventos rejeitados por contrato/topologia no edge.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_EDGE_LATENCY: MetricSpec(
        METRIC_EDGE_LATENCY,
        "Milliseconds",
        "Latência de processamento/fan-out no edge.",
        (SERVICE_TELEMETRY_EDGE,),
        "Average",
    ),
    METRIC_EDGE_CROSS_TENANT_DROPPED: MetricSpec(
        METRIC_EDGE_CROSS_TENANT_DROPPED,
        "Count",
        "Mensagens de outro tenant descartadas no edge.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_EDGE_FANOUT_ERRORS: MetricSpec(
        METRIC_EDGE_FANOUT_ERRORS,
        "Count",
        "Falhas de publicação/fan-out no edge.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_PUBLISHED: MetricSpec(
        METRIC_STREAM_PUBLISHED,
        "Count",
        "Eventos anexados ao Redis Stream da aplicação.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_EVENTS_SENT: MetricSpec(
        METRIC_STREAM_EVENTS_SENT,
        "Count",
        "Eventos envidados por conexões SSE.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_GAPS: MetricSpec(
        METRIC_STREAM_GAPS,
        "Count",
        "Frames de gap emitidos em streams SSE.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_CONNECTIONS_OPENED: MetricSpec(
        METRIC_STREAM_CONNECTIONS_OPENED,
        "Count",
        "Assinaturas SSE abertas.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_CONNECTIONS_CLOSED: MetricSpec(
        METRIC_STREAM_CONNECTIONS_CLOSED,
        "Count",
        "Assinaturas SSE encerradas.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_STREAM_ACTIVE_CONNECTIONS: MetricSpec(
        METRIC_STREAM_ACTIVE_CONNECTIONS,
        "Count",
        "Assinaturas SSE ativas no momento da amostra.",
        (SERVICE_TELEMETRY_EDGE,),
        "Maximum",
    ),
    METRIC_WEBHOOK_DELIVERED: MetricSpec(
        METRIC_WEBHOOK_DELIVERED,
        "Count",
        "Entregas de webhook concluídas com 2xx.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_WEBHOOK_FAILED: MetricSpec(
        METRIC_WEBHOOK_FAILED,
        "Count",
        "Tentativas de entrega de webhook que falharam.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_WEBHOOK_DEAD_LETTERED: MetricSpec(
        METRIC_WEBHOOK_DEAD_LETTERED,
        "Count",
        "Entregas de webhook encerradas como dead/DLQ.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_WEBHOOK_RETRY_SCHEDULED: MetricSpec(
        METRIC_WEBHOOK_RETRY_SCHEDULED,
        "Count",
        "Retries de webhook agendados.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_WEBHOOK_LATENCY: MetricSpec(
        METRIC_WEBHOOK_LATENCY,
        "Milliseconds",
        "Latência de uma tentativa de entrega de webhook.",
        (SERVICE_TELEMETRY_EDGE,),
        "Average",
    ),
    METRIC_WEBHOOK_QUEUE_ENQUEUED: MetricSpec(
        METRIC_WEBHOOK_QUEUE_ENQUEUED,
        "Count",
        "Envelopes enfileirados na fila durável de webhooks.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_WEBHOOK_QUEUE_TRIMMED: MetricSpec(
        METRIC_WEBHOOK_QUEUE_TRIMMED,
        "Count",
        "Entradas descartadas por limite da fila/DLQ de webhooks.",
        (SERVICE_TELEMETRY_EDGE,),
    ),
    METRIC_QUEUE_DEPTH: MetricSpec(
        METRIC_QUEUE_DEPTH,
        "Count",
        "Profundidade total (ready + unacked) da fila RabbitMQ do tenant.",
        (SERVICE_CONTROL_API,),
        "Maximum",
    ),
    METRIC_QUEUE_READY: MetricSpec(
        METRIC_QUEUE_READY,
        "Count",
        "Mensagens prontas (sem consumidor) na fila RabbitMQ do tenant.",
        (SERVICE_CONTROL_API,),
        "Maximum",
    ),
    METRIC_QUEUE_UNACKED: MetricSpec(
        METRIC_QUEUE_UNACKED,
        "Count",
        "Mensagens entregues sem ack na fila RabbitMQ do tenant.",
        (SERVICE_CONTROL_API,),
        "Maximum",
    ),
    METRIC_QUEUE_LAG: MetricSpec(
        METRIC_QUEUE_LAG,
        "Count",
        "Lag de fila (mensagens ready aguardando consumo).",
        (SERVICE_CONTROL_API,),
        "Maximum",
    ),
    METRIC_USAGE_DEVICES: MetricSpec(
        METRIC_USAGE_DEVICES,
        "Count",
        "Dispositivos provisionados (evento contado por delta).",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_UPLINKS: MetricSpec(
        METRIC_USAGE_UPLINKS,
        "Count",
        "Uplinks aceitos na ingestão HTTP.",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_DOWNLINKS: MetricSpec(
        METRIC_USAGE_DOWNLINKS,
        "Count",
        "Downlinks aceitos para envio.",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_BYTES_UPLINK: MetricSpec(
        METRIC_USAGE_BYTES_UPLINK,
        "Bytes",
        "Bytes de payload de uplinks aceitos.",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_BYTES_DOWNLINK: MetricSpec(
        METRIC_USAGE_BYTES_DOWNLINK,
        "Bytes",
        "Bytes de payload de downlinks aceitos.",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_STORAGE_BYTES: MetricSpec(
        METRIC_USAGE_STORAGE_BYTES,
        "Bytes",
        "Gauge diário de storage por tenant/app.",
        (SERVICE_CONTROL_API,),
        "Maximum",
    ),
    METRIC_USAGE_API_REQUESTS: MetricSpec(
        METRIC_USAGE_API_REQUESTS,
        "Count",
        "Requisições bem-sucedidas na API externa.",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_WEBHOOK_DELIVERIES: MetricSpec(
        METRIC_USAGE_WEBHOOK_DELIVERIES,
        "Count",
        "Entregas de webhook criadas (não cada retry).",
        (SERVICE_CONTROL_API,),
    ),
    METRIC_USAGE_WRITE_FAILED: MetricSpec(
        METRIC_USAGE_WRITE_FAILED,
        "Count",
        "Falhas best-effort de escrita de uso.",
        (SERVICE_CONTROL_API,),
    ),
}


def metric_spec(name: str) -> MetricSpec:
    """Retorna o spec do catálogo; ``KeyError`` se a métrica não existe."""
    return METRIC_CATALOG[name]
