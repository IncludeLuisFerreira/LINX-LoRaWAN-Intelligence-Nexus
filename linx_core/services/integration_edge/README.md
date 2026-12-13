# integration_edge

Borda pública da **API externa headless** do LINX (#367). Autentica a requisição
por API key (`Authorization: Bearer linx_live_...`), aplica isolamento de app,
escopo, rate limit e auditoria, e faz proxy das rotas `/api/v1/ext/v1/*` para os
backends internos (`control_api` para REST, `telemetry_edge` para telemetria e
stream SSE). Não fala com banco nem com broker; só conhece URLs internas e um
Redis dedicado (cache de credenciais + rate limit).

- Pacote: `integration_edge`
- Porta interna: `8000` (no Compose publicada em `127.0.0.1:8012`)
- Prefixo público: `/api/v1/ext/v1`
- OpenAPI público dedicado: `/api/v1/ext/v1/openapi.json` (só rotas externas)

## Estrutura

```
integration_edge/
├── Dockerfile
├── docker-entrypoint.sh
├── pyproject.toml
├── src/integration_edge/
│   ├── main.py         # create_app, rotas externas, auditoria, SSE
│   ├── proxy.py        # traduz /api/v1/ext/v1 → /internal/v1 dos backends
│   ├── auth.py         # valida API key (via control_api)
│   ├── cache.py        # cache de credenciais (Redis)
│   ├── rate_limit.py   # limite por credencial
│   ├── audit.py        # auditoria best-effort em lote
│   ├── clients.py      # httpx.AsyncClient compartilhado
│   ├── redis_client.py # cliente Redis (cache/rate limit)
│   ├── openapi.py      # OpenAPI só com rotas públicas
│   └── config.py       # Settings
└── tests/
```

## Rotas (proxy)

| Método | Rota | Escopo | Backend |
| :----: | ---- | ------ | ------- |
| `GET` | `/apps/{app_id}` | `apps:read` | control_api |
| `GET`/`POST`/`DELETE` | `/apps/{app_id}/devices[...]` | `devices:read`/`devices:write` | control_api |
| `GET` | `/apps/{app_id}/alerts` | `alerts:read` | control_api |
| `POST` | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` | control_api |
| `GET`/`POST`/`PATCH`/`DELETE` | `/apps/{app_id}/webhooks[...]` | `webhooks:read`/`webhooks:write` | control_api |
| `GET` | `/apps/{app_id}/telemetry` e `/apps/{app_id}/devices/{dev_eui}/telemetry` | `telemetry:read` | telemetry_edge |
| `GET` | `/apps/{app_id}/stream` | `telemetry:read` (ou `?ticket=`) | telemetry_edge |
| `POST` | `/apps/{app_id}/stream/tickets` | `telemetry:read` | telemetry_edge |

Todas as rotas acima vivem sob o prefixo `/api/v1/ext/v1`. Os probes
`/health` e `/ready` e o `/api/v1/ext/v1/openapi.json` são as exceções fora
do proxy.

Regras de segurança:

- A API key só é aceita no header `Authorization`; **nunca** na query string.
- `app_id` da URL precisa ser o da credencial, senão `404` (não revela outras
  apps).
- O SSE aceita `?ticket=` (ticket efêmero para browser) ou Bearer (server-to-server).
- Auditoria grava método, path sem query, status, latência, IP e UA — nunca
  Authorization/corpo.

## Configuração

| Variável | Default | Uso |
| -------- | ------- | --- |
| `CONTROL_API_URL` | `http://control_api:8000` | Backend REST. |
| `TELEMETRY_EDGE_URL` | `http://telemetry_edge:8000` | Backend de telemetria/SSE. |
| `EDGE_SERVICE_TOKEN` | — | Token de serviço que identifica o edge (vem de `control_api.env`). |
| `EXT_REDIS_URL` | `redis://redis:6379/2` | Cache de credenciais + rate limit. |
| `EXT_CACHE_TTL_SECONDS` | `30` | TTL do cache de credenciais. |
| `EXT_API_RATE_LIMIT_DEFAULT` | `60/minute` | Limite por credencial. |
| `EXT_RATE_LIMIT_FAIL_OPEN` | `false` | Comportamento se o Redis cair. |
| `AUDIT_WORKER_ENABLED` | `true` | Liga o worker de auditoria. |

## Execução

```bash
poetry install
poetry run uvicorn integration_edge.main:app --port 8012
```

> Precisa de `EDGE_SERVICE_TOKEN` (e demais segredos da API externa) do
> `control_api.env`, não do `.env`: `set -a; . ../../control_api.env; set +a`.

## Testes

```bash
poetry run pytest
```
