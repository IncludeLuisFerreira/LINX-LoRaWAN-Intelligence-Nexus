# Quotas, limites e rate limit por tenant (#444)

## Modelo e precedência

Tabela `tenant_quota(tenant_id PK/FK tenant ON DELETE CASCADE, resource PK,
limit BIGINT NOT NULL DEFAULT 0 CHECK >= 0, updated_at)`, criada pela
migration `a444b8c9d0e1` (identity_api, `down_revision=d3e4f5a6b7c8`). Default
`0` é apenas físico: a migration **não semeia linhas** (ausência de linha
preserva legado/ilimitado). `limit=0` explícito bloqueia com `403
feature_disabled`.

Precedência única para `devices`/`gateways`: linha em `tenant_quota` existe e
manda; se ausente, cai no legado `tenant.max_device_count` /
`tenant.max_gateway_count` (`0` = ilimitado). Para `gateways`,
`can_have_gateways=false` sempre bloqueia com `403 feature_disabled`. Demais
recursos: linha presente manda; ausência = ilimitado.

## Recursos

| resource | unidade | fonte | enforcement nesta fase |
|---|---|---|---|
| `applications` | contagem de linhas | `Application.tenant_id` | `POST /tenant/{id}/applications` (mesma transação) |
| `devices` | contagem de linhas | `Device JOIN Application` | `DeviceService.provision` (mesma transação) |
| `gateways` | contagem de gateways | sem modelo local; fonte real no ChirpStack (documentado) | resolução de limite/flag; sem rota de criação local |
| `containers` | contagem de linhas | `ApplicationInstance JOIN Application` | criação de instância/job em `POST /applications` |
| `downlinks_per_day` | mensagens/ dia UTC | `DownlinkQueue` (fila/worker) | Fase 2 — ver #461 |
| `uplinks_per_day` | eventos/dia UTC | ingestão canônica/telemetria | Fase 2 — ver #461 |
| `storage_bytes` | bytes persistidos | store central/telemetria (a definir) | Fase 2 — ver #462 |

## Enforcement e erros

- `services/quota.py` adquire `SELECT ... FOR UPDATE` no tenant e valida na
  mesma transação que insere a linha (`Application`, `Device`,
  `ApplicationInstance`), antes de job/provisionamento. Cobre JWT, service
  token e chamadas internas.
- `403` somente para feature desabilitada/limite 0 explícito:
  `{"code":"feature_disabled","resource":...,"limit":0,"current":...}`.
- `429` para quota numérica excedida:
  `{"code":"quota_exceeded","resource":...,"limit":...,"current":...}`, sem
  `Retry-After`.
- `503` rate limit indisponível (Redis fail-closed) ou pool de portas do
  provisioner esgotado (`RESOURCE_EXHAUSTED`, sem alterar proto/DB).
- Grandfathering: tenants acima do limite mantêm recursos; leitura, update e
  delete continuam permitidos; somente nova criação/aumento é rejeitado.

## Rate limit por tenant

Reutiliza `rate_limit.py` (mesma janela Lua), namespace
`tenant:rl:{tenant_id}`, fail-closed 503 respeitando
`EXT_RATE_LIMIT_FAIL_OPEN`; aplicado em `POST /tenant/{id}/applications`,
`POST /devices` e `POST /downlinks`. Headers `X-RateLimit-*` e
`Retry-After` apenas no 429 temporal.

## Provisioner

`allocate_port` levanta `PortPoolExhausted(ProvisioningError)` quando
8100–9100 esgota; `server.py` mapeia explicitamente para gRPC
`RESOURCE_EXHAUSTED`; o cliente compartilhado/control_api traduz para 503.
Rotas de provisionamento documentam 403/429/503 no OpenAPI.

## Follow-ups Fase 2 (ligados a #444)

- #461: quota diária de uplinks/downlinks (`*_per_day`).
- #462: quota de `storage_bytes`.
