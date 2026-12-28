# Issue #447 — SSE/stream durável e confiável

## Decisão
- Redis Streams por app (`linx.telemetry.stream.{app_id}`) com `XADD MAXLEN ~`
  explícito (`STREAM_MAXLEN`), `XREAD BLOCK` sem consumer group, cliente Redis
  dedicado por conexão (`socket_timeout=None`) e limite de conexões. O
  TimescaleDB local é a fonte de verdade; o stream é retenção curta.
- `id:` SSE é o stream ID puro; o payload inclui `cursor` composto
  `time|dev_eui|event_type`. Eventos só recuperados do store (podados do
  stream) são emitidos sem `id:` e retomam pelo cursor composto; IDs futuros
  são rejeitados (400) e nunca iniciam `XREAD` futuro.
  `Last-Event-ID` aceita stream ID (preferencial), cursor composto legado e
  timestamp puro legado (exclusivo no instante).
- Watermark imutável (último stream ID + cursor) capturado antes do `XREAD`;
  subscrição live antes do replay ASC paginado com upper bound, buffer e dedup
  por stream ID/cursor (stream tem precedência sobre o backfill).
- Gap apenas por trim (não por salto numérico de ID) ou limite/timeout de
  backfill; `event: gap` JSON com `reason`, `last_id`, `oldest_id`, `cursor`.
  Overflow do buffer emite gap e liberta a subscrição.

## Fora do escopo / follow-up
- O WebSocket do `telemetry_consumer` continua com broadcaster em memória e
  não recebe Redis no compose. Criar issue de follow-up para migrar o WS para
  Redis Streams (ou equivalente) e adicionar a infraestrutura Redis ao
  consumer, reutilizando o contrato de stream IDs/gap/dedup.
