# Billing e Metering por tenant (#457)

O LINX mede uso agregado por `tenant_id` + `app_id` + métrica + dia **UTC**.
Não há preços, valores monetários nem pró-rata nesta fase: o relatório de
billing é um resumo de **quantidades, limites, percentual e excedente**.

## Modelo de dados

- `usage_daily` (PK `tenant_id, app_id, metric, day`): rollup diário.
  - Contadores usam `INSERT ... ON CONFLICT DO UPDATE value = value + delta`.
  - `storage_bytes` é **gauge diário** (snapshot 00:00 UTC) e usa `SET` com
    valor absoluto, nunca delta.
- `usage_event` (PK `event_id, metric`): claim idempotente. O delta só é
  aplicado depois de inserir o claim único; retries/reprocessamentos com o
  mesmo `event_id` estável não duplicam uso.
- `tenant.plan`: plano canônico `free | standard | pro` (sem `enterprise`),
  espelhado em `tenant.tags["plan"]` para o contrato de retenção (#449).
- Migrations: `identity_api` (`tenant.plan` + backfill de `tags["plan"]`) e
  `control_api` (`0010`, revisão `e1f2a3b4c5d6`, tabelas de uso). As tabelas
  de uso não têm FK para preservar o histórico após teardown.

## Métricas e pontos de emissão

| Métrica | Tipo | Ponto de emissão | Idempotência |
| --- | --- | --- | --- |
| `devices` | contador | criação de device (JWT, externo e interno) | `device:<id>` |
| `uplinks` | contador | `POST /api/v1/ingest/...` após publicar evento | `uplink:<event_id>` |
| `bytes_uplink` | contador | mesmo ponto (tamanho do payload recebido) | `uplink:<event_id>` |
| `downlinks` | contador | `DownlinkService.enqueue` aceito (direto ou fila) | `downlink:req:<uuid>` / `downlink:queue:<id>` |
| `bytes_downlink` | contador | mesmo ponto (`len(payload)`) | mesmo `event_id` |
| `api_requests` | contador | requisição bem-sucedida na API externa | `api_request:<request_id>` |
| `webhook_deliveries` | contador | entrega de webhook **criada** no edge | `webhook_delivery:<app>:<webhook>:<event>` |
| `storage_bytes` | gauge (SET) | `StorageGaugeCollector` diário 00:00 UTC | por dia/app (valor absoluto) |

Escritas de metering são **best-effort** em sessão própria, fora da transação
crítica da operação: falhas nunca derrubam a rota/entrega, mas são registradas
com log `usage.write_failed` e métrica EMF `UsageWriteFailed`. O uso é
aproximado (pode perder um incremento em falha de infraestrutura), não uma
fonte transacional exata.

Métricas EMF `Usage*` são emitidas após o commit, com as dimensões permitidas
`Service`/`TenantId`/`AppId` (além do agregado somente `Service`):
`UsageDevices`, `UsageUplinks`, `UsageDownlinks`, `UsageBytesUplink`,
`UsageBytesDownlink`, `UsageStorageBytes`, `UsageApiRequests`,
`UsageWebhookDeliveries` e `UsageWriteFailed`.

## Planos e limites base

Precedência: override explícito em `tenant_quota` (quando existir) vence o
limite base do plano. Sem override, vale a matriz:

| Recurso (`tenant_quota` / métrica) | free | standard | pro |
| --- | ---: | ---: | ---: |
| `devices` / `devices` | 10 | 100 | 1.000 |
| `uplinks_per_day` / `uplinks` | 1.000 | 100.000 | 1.000.000 |
| `downlinks_per_day` / `downlinks` | 100 | 10.000 | 100.000 |
| `api_requests_per_day` / `api_requests` | 10.000 | 100.000 | 1.000.000 |
| `webhook_deliveries_per_day` / `webhook_deliveries` | 1.000 | 50.000 | 500.000 |
| `storage_bytes` / `storage_bytes` | 10 MiB | 1 GiB | 10 GiB |

### Aviso (80%) e bloqueio (100%)

- A partir de **80%** do limite: header `X-Usage-Warning` nas respostas REST
  elegíveis (ingestão, devices, downlinks, API externa) e evento de auditoria
  `usage.threshold_warning` (`resource_type="usage"`, uma vez por
  tenant/recurso/dia).
- Ao ultrapassar **100%**: `429 plan_limit_exceeded` com corpo
  `{"code":"plan_limit_exceeded","resource":...,"limit":...,"current":...,"plan":...}`
  (sem `Retry-After`), distinto de `quota_exceeded`.
- **Uplink**: o bloqueio ocorre na rota HTTP de ingestão
  (`POST /api/v1/ingest/v1/{provider_type}/{connection_id}`) **antes** de
  aceitar/publicar o evento. O `telemetry_consumer` não é ponto primário de
  429/DLQ. Evento rejeitado (por limite, validação ou 404) não soma uso.
- **Grandfathering**: recursos existentes nunca são apagados. Após um
  downgrade, se o tenant já está acima do limite, leituras/updates/deletes
  continuam permitidos e apenas **novas entradas/eventos** são bloqueados.
- **Mudança de plano** (`PATCH /api/v1/admin/tenants/{tenant_id}/plan`,
  auditada como `plan_change`) vale imediatamente para as checagens; o uso
  diário já registrado não é recalculado e não há pró-rata.

## Rotas

- `GET /api/v1/tenant/{tenant_id}/usage` — período `period=YYYY-MM` ou
  `from`/`to` (datas inclusivas, default mês UTC corrente), filtros opcionais
  `app_id`/`metric`; devolve plano, totais, quebra por app e limites com
  percentual/excedente. Exige acesso de leitura ao tenant.
- `GET /api/v1/tenant/{tenant_id}/usage/export` — `since`, `until`, `limit`
  (máx. 10.000), `format=jsonl|csv`; streaming e auditoria `export`
  (`resource_type="usage"`).
- `GET /api/v1/admin/billing/usage` — admin global ou `X-Service-Token`;
  `tenant_id` opcional.
- `GET /api/v1/admin/billing/usage/export` — idem, export auditado.
- `PATCH /api/v1/admin/tenants/{tenant_id}/plan` — body
  `{"plan":"free|standard|pro"}`; admin global ou service token.
- `POST /internal/v1/applications/{app_id}/usage-events` — callback interno
  do `telemetry_edge` autenticado por `X-Edge-Service-Token` (token derivado
  da app) + `X-Linx-App-Id`, usado para `webhook_deliveries`.

## Storage gauge (00:00 UTC)

`StorageGaugeCollector` agenda o snapshot para o próximo **00:00 UTC**
(`seconds_until_utc_midnight`) e grava `value` absoluto por app/dia com
`record_storage_gauge` (upsert `SET`, nunca `+delta`). Reexecutar o snapshot
no mesmo dia sobrescreve o valor em vez de somar.

## Fora de escopo

- Preços, overage monetário, faturas/PDF e integração com gateway de
  pagamento.
- Recálculo retroativo/pró-rata ao mudar de plano.
- Coleta real do storage no TimescaleDB de cada tenant: o coletor recebe uma
  fonte/snapshot compatível com `(tenant_id, app_id, bytes)`.
