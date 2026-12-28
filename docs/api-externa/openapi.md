# Referência OpenAPI da API externa

A API externa do Linx publica um único documento OpenAPI, gerado a partir das
rotas servidas pelo `integration-edge`:

```text
GET /api/v1/ext/v1/openapi.json
```

O documento é **público** (não exige API key), mas o gateway aplica rate limit
por IP. Ele pode ser consumido por geradores de client, importadores de
Postman/Insomnia e validadores de contrato.

## Garantia de escopo

O documento expõe **somente** as rotas públicas sob `/api/v1/ext/v1/*`:

- rotas internas (`/internal/*`) não aparecem;
- rotas do console/tenant (`/api/v1/tenant/*`) não aparecem;
- endpoints operacionais do próprio edge (`/health`, `/ready`) e o próprio
  `openapi.json` não aparecem como recursos da API.

Essa garantia é implementada em
`linx_core/services/integration_edge/src/integration_edge/openapi.py`
(`build_external_openapi`) e verificada por
`linx_core/services/integration_edge/tests/test_openapi.py`
(`test_only_external_routes`, `test_no_internal_or_tenant` e
`test_external_contract_paths_present`).

## Rotas publicadas

| Método | Rota | Escopo |
|---|---|---|
| `GET` | `/apps/{app_id}` | `apps:read` |
| `GET` | `/apps/{app_id}/devices` | `devices:read` |
| `POST` | `/apps/{app_id}/devices` | `devices:write` |
| `DELETE` | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` |
| `GET` | `/apps/{app_id}/alerts` | `alerts:read` |
| `POST` | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | `telemetry:read` |
| `GET` | `/apps/{app_id}/telemetry` | `telemetry:read` |
| `GET` | `/apps/{app_id}/webhooks` | `webhooks:read` |
| `POST` | `/apps/{app_id}/webhooks` | `webhooks:write` |
| `PATCH` | `/apps/{app_id}/webhooks/{webhook_id}` | `webhooks:write` |
| `DELETE` | `/apps/{app_id}/webhooks/{webhook_id}` | `webhooks:write` |
| `GET` | `/apps/{app_id}/webhooks/{webhook_id}/deliveries` | `webhooks:read` |
| `POST` | `/apps/{app_id}/webhooks/{webhook_id}/rotate-secret` | `webhooks:write` |
| `POST` | `/apps/{app_id}/webhooks/{webhook_id}/deliveries/{delivery_id}/replay` | `webhooks:write` |
| `GET` | `/apps/{app_id}/webhooks/{webhook_id}/dlq` | `webhooks:read` |
| `POST` | `/apps/{app_id}/stream/tickets` | `telemetry:read` |
| `GET` | `/apps/{app_id}/stream` | `telemetry:read` |

O prefixo completo de cada rota é `/api/v1/ext/v1`.

## Exemplo

```bash
curl -sS https://api.seudominio.com/api/v1/ext/v1/openapi.json \
  | jq '.info, (.paths | keys)'
```

Para autenticação, quickstart, telemetria (histórico e SSE), webhooks e
tratamento de erros, consulte o [Guia de integração](integration-guide.md).
