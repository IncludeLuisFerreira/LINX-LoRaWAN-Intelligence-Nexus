# Referência OpenAPI da API externa

A API externa do Linx publica um único documento OpenAPI, gerado a partir das
rotas servidas pelo `integration-edge`:

```text
GET /api/v1/ext/v1/openapi.json
```

O documento é **público** (não exige API key), mas o gateway aplica rate limit
por IP. Ele pode ser consumido por geradores de client, importadores de
Postman/Insomnia e validadores de contrato.

> **Onboarding:** `POST /api/v1/onboarding/infra` é rota de gestão do
> `control_api` (JWT owner ou `X-Service-Token` ops + `Idempotency-Key`;
> cria tenant/aplicação ou reutiliza `tenant_id`), não uma rota da API externa;
> por isso não aparece neste
> OpenAPI público `/api/v1/ext/v1/openapi.json`. O contrato e exemplos estão no
> [Guia de integração](integration-guide.md#11-onboarding-self-service-saas-e-infraheadless).
>
> **Divergência conhecida entre `control_api` e `integration_edge`:** o gateway
> encaminha `/api/v1/ext/` para o `integration_edge`, e o OpenAPI público é o
> documento do edge. O `control_api` também implementa rotas externas sob
> `/api/v1/ext/v1` (incluindo `network_connections`), mas o `integration_edge`
> ainda **não roteia** `network-connections` nem as inclui neste OpenAPI. Não
> trate essas rotas como disponíveis na borda pública até o follow-up de
> exposição no edge.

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

## Rotas existentes no `control_api` ainda não publicadas no edge

O `control_api` já implementa o contrato de conexões southbound em
`/api/v1/ext/v1/apps/{app_id}/network-connections` com os escopos
`network:read` e `network:write` (ambos aceitos na allowlist de escopos):

| Método | Rota (prefixo `/api/v1/ext/v1`) | Escopo |
| --- | --- | --- |
| `GET` | `/apps/{app_id}/network-connections` | `network:read` |
| `POST` | `/apps/{app_id}/network-connections` | `network:write` |
| `POST` | `/apps/{app_id}/network-connections/{connection_id}/rotate-ingest-token` | `network:write` |
| `DELETE` | `/apps/{app_id}/network-connections/{connection_id}` | `network:write` |

Essas rotas **não** fazem parte do OpenAPI público gerado pelo `integration_edge`
e **não são roteadas pelo edge público hoje** (o `test_openapi` do edge não as
lista). A gestão de conexões e do `ingest_token` (`linx_ingest_...`, exibido uma
única vez na criação/rotação) é feita pelo console/JWT, conforme o
[Guia de integração](integration-guide.md#10-ingestao-southbound-e-modo-infraheadless).
Expor `network-connections` no `integration_edge` e atualizar
`test_openapi`/OpenAPI público é um follow-up separado.

## Exemplo

```bash
curl -sS https://api.seudominio.com/api/v1/ext/v1/openapi.json \
  | jq '.info, (.paths | keys)'
```

Para autenticação, quickstart, telemetria (histórico e SSE), webhooks e
tratamento de erros, consulte o [Guia de integração](integration-guide.md).
