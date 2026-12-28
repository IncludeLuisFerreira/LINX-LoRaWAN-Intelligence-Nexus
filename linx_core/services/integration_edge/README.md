# integration_edge

Borda pública da **API externa headless** do LINX. Autentica API keys, aplica
escopo e rate limit, registra auditoria e faz proxy para o `control_api` e para
o `telemetry_edge` do tenant de cada aplicação. Não acessa banco nem broker.

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Framework | FastAPI + Uvicorn |
| Porta interna | `8000` |
| Porta publicada no host (Compose) | `127.0.0.1:8012:8000` |
| Prefixo público | `/api/v1/ext/v1` |
| OpenAPI público | `GET /api/v1/ext/v1/openapi.json` |

## Responsabilidades

- Validar `Authorization: Bearer linx_live_...` contra o `control_api`.
- Cachear a credencial validada no Redis (`EXT_REDIS_URL`).
- Aplicar rate limit por `credential_id` (janela deslizante no Redis).
- Garantir isolamento de aplicação: o `app_id` da rota precisa ser o da
  credencial; divergência responde `404`.
- Injetar headers internos confiáveis e remover headers de identidade do
  cliente.
- Repassar respostas em streaming (preserva SSE).
- Enfileirar e enviar em lote o log de auditoria ao `control_api`.

## Rotas externas

Todas exigem API key, exceto o stream com ticket (ver abaixo).

| Método | Rota | Escopo | Backend |
| :----: | ---- | ------ | ------- |
| `GET` | `/apps/{app_id}` | `apps:read` | control_api |
| `GET` | `/apps/{app_id}/devices` | `devices:read` | control_api |
| `POST` | `/apps/{app_id}/devices` | `devices:write` | control_api |
| `DELETE` | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` | control_api |
| `GET` | `/apps/{app_id}/alerts` | `alerts:read` | control_api |
| `POST` | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` | control_api |
| `GET` | `/apps/{app_id}/webhooks` | `webhooks:read` | control_api |
| `POST` | `/apps/{app_id}/webhooks` | `webhooks:write` | control_api |
| `PATCH` | `/apps/{app_id}/webhooks/{webhook_id}` | `webhooks:write` | control_api |
| `DELETE` | `/apps/{app_id}/webhooks/{webhook_id}` | `webhooks:write` | control_api |
| `GET` | `/apps/{app_id}/webhooks/{webhook_id}/deliveries` | `webhooks:read` | control_api |
| `GET` | `/apps/{app_id}/telemetry` | `telemetry:read` | telemetry_edge do tenant |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | `telemetry:read` | telemetry_edge do tenant |
| `POST` | `/apps/{app_id}/stream/tickets` | `telemetry:read` | telemetry_edge do tenant |
| `GET` | `/apps/{app_id}/stream` | `telemetry:read` **ou** ticket | telemetry_edge do tenant |

### SSE e ticket efêmero

- **Browser**: `POST /apps/{app_id}/stream/tickets` com API key no header,
  depois `GET /apps/{app_id}/stream?ticket=...`. O edge não valida o ticket;
  apenas repassa ao `telemetry_edge` sem injetar identidade interna. A API key
  nunca é aceita na query string.
- **Server-to-server**: `GET /apps/{app_id}/stream` com
  `Authorization: Bearer linx_live_...`; o fluxo normal de auth, escopo,
  isolamento, rate limit e headers internos é aplicado.

## Pipeline de uma requisição

```
API key ──> auth.py ──(cache Redis / POST control_api /internal/v1/api-credentials/validate)
              │
              ├── 401 chave inválida/expirada/revogada
              ▼
        isolamento app (404 se divergir)
              ▼
        rate limit por credential_id (429/503)
              ▼
        escopo da credencial (403)
              ▼
        proxy.py ──> control_api /internal/v1/...
              │        └─ GET /applications/{app_id}/telemetry-edge-url
              │           (resolução da URL do edge do tenant)
              ├──> telemetry_edge do tenant /internal/v1/...
              │
              └── headers internos: X-Edge-Service-Token, X-Linx-App-Id,
                  X-Linx-Credential-Id, X-Linx-Request-Id, X-Linx-Client-IP
```

Em produção a URL do `telemetry_edge` nunca é global: o edge resolve
`ApplicationInstance.telemetry_edge_url` da aplicação via rota interna do
`control_api` (autenticada com o `APP_SERVICE_TOKEN` derivado da app em
`X-Edge-Service-Token`/`X-Linx-App-Id`).

Headers de identidade enviados pelo cliente (`Authorization`, `Cookie`,
`X-Edge-Service-Token`, `X-Linx-*`) são sempre descartados e substituídos.

## Auditoria

O middleware enfileira uma entrada por requisição em `/api/v1/ext/v1` (exceto
o próprio OpenAPI) com método, path sem query, status, latência, IP, UA e
`request_id`. Um worker envia os lotes a
`POST {CONTROL_API_URL}/internal/v1/api-request-logs` assinados com HMAC
(`X-Linx-Edge-Timestamp`/`X-Linx-Edge-Signature`), sem token estático em
trânsito. Nunca guarda chave, `Authorization`, corpo ou headers completos.
Falha de auditoria não derruba a resposta.

## Endpoints operacionais

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/health` | Liveness (`{"status":"ok"}`, sem dependências). |
| `GET` | `/ready` | Readiness; verifica o Redis (`503` se indisponível). |

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `CONTROL_API_URL` | Backend REST interno e resolução da URL do edge do tenant. | `http://control_api:8000` |
| `TELEMETRY_EDGE_URL_FALLBACK` | Fallback explícito apenas para testes/ferramentas locais; vazio em produção. | *(vazio)* |
| `EDGE_SERVICE_TOKEN` | Segredo HMAC das chamadas core-only ao `control_api` (assina timestamp+method+path+body; não vai em header como token). | obrigatório |
| `APP_SERVICE_TOKEN_PEPPER` | Pepper que deriva o `APP_SERVICE_TOKEN` por aplicação enviado ao `control_api`/`telemetry_edge`. | obrigatório |
| `EXT_REDIS_URL` | Redis de cache e rate limit (DB 2 no Compose). | `redis://redis:6379/2` |
| `EXT_CACHE_TTL_SECONDS` | TTL do cache de credencial. | `30` |
| `EXT_API_RATE_LIMIT_DEFAULT` | Limite por credencial (`60/minute`). | `60/minute` |
| `EXT_RATE_LIMIT_FAIL_OPEN` | Se `true`, Redis fora libera tráfego; padrão fail-closed (`503`). | `false` |
| `UPSTREAM_TIMEOUT_SECONDS` | Timeout dos backends. | `30` |
| `AUDIT_WORKER_ENABLED` | Liga o envio de auditoria. | `true` |
| `AUDIT_BATCH_SIZE` / `AUDIT_FLUSH_INTERVAL_SECONDS` / `AUDIT_MAX_QUEUE` | Ajustes da fila de auditoria. | `50` / `1` / `1000` |

## Como rodar e testar

```bash
poetry -C services/integration_edge install
poetry -C services/integration_edge run uvicorn integration_edge.main:app --port 8012

docker compose up -d integration_edge

poetry -C services/integration_edge run pytest
```

## Relações com outros serviços

- **control_api**: validação de credenciais, auditoria, backend das rotas
  REST internas e resolução da URL do edge de cada aplicação.
- **telemetry_edge (por tenant)**: histórico, tickets e SSE, roteados pela URL
  da aplicação informada pelo `control_api`.
- **Redis**: cache de credencial e rate limit.
- **gateway**: encaminha `/api/v1/ext/` para cá, com buffering desligado e
  timeouts longos para o SSE.
