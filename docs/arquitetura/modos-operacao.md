# Modos de operação: SaaS plug-and-play e Infra/headless

O LINX oferece duas modalidades sobre a mesma base de conectividade: a rede de
**gateways compartilhados** da LINX, o **ChirpStack** como Network Server e o
roteamento de uplinks via MQTT → `routing` → RabbitMQ para o ambiente isolado
de cada aplicação.

| Dimensão | SaaS plug-and-play | Infra/headless |
| --- | --- | --- |
| Conectividade rádio | Gateways compartilhados operados pela LINX | Gateways compartilhados operados pela LINX (ou rede própria via conexão southbound aceita) |
| Network Server | ChirpStack da LINX | ChirpStack da LINX |
| Ingestão e roteamento | MQTT → `routing` → RabbitMQ por tenant | Mesmo pipeline, com ingestão HTTP southbound opcional |
| Persistência | TimescaleDB isolado por aplicação | TimescaleDB isolado por aplicação |
| Consumo | Dashboard, regras, alertas e downlink no console | API externa, webhooks e SSE no sistema do cliente ou de terceiros |
| Onboarding | Cliente instala sensores e usa o plano de controle | Cliente integra via credenciais de aplicação e consome os dados no próprio sistema |

## Responsabilidades

| LINX | Cliente |
| --- | --- |
| Opera os gateways compartilhados, o ChirpStack, o `routing` e o RabbitMQ | Opera os sensores e o sistema que consome os dados |
| Provisiona e isola o ambiente de cada aplicação (containers, banco e credenciais) | Mantém suas credenciais em cofre de segredos e integra servidor-a-servidor |
| Garante ingestão, persistência, stream, webhooks e API externa | Escolhe o meio de consumo: REST/telemetria, webhooks, SSE ou integração de rede própria |
| Aplica autenticação, escopos, rate limit e auditoria | Respeita escopos mínimos, valida assinaturas de webhook e deduplica eventos |

## Fluxo compartilhado

```mermaid
flowchart LR
    S["Sensores LoRaWAN"] --> GW["Gateways compartilhados LINX"]
    GW --> CS["ChirpStack (Network Server LINX)"]
    CS --> MQTT["MQTT Broker"]
    MQTT --> RT["routing"]
    RT --> RMQ{{"RabbitMQ<br/>exchange por tenant"}}
    RMQ --> TC["telemetry_consumer do tenant"]
    TC --> TS[("TimescaleDB isolado")]
    TS --> TE["telemetry_edge do tenant"]
    TE --> API["API externa / webhooks / SSE"]
    API --> CLI["Sistema do cliente (Infra/headless)"]
    DASH["Dashboard SaaS"] --> TC
    CS -. "downlink (gRPC)" .-> GW
```

O caminho de uplink é único: os gateways entregam ao ChirpStack, o ChirpStack
publica no MQTT, o `routing` normaliza e publica no RabbitMQ do tenant, e o
`telemetry_consumer` persiste no TimescaleDB local da aplicação. O
`telemetry_edge` do tenant atende a leitura histórica, o stream SSE e os
webhooks. No modo SaaS o cliente usa o dashboard e as regras do console; no
modo Infra/headless o cliente consome os mesmos dados no próprio sistema ou em
terceiros via API externa, webhooks e SSE.

## Conexões southbound e rede própria (Infra/headless)

Além dos gateways compartilhados, uma aplicação pode receber uplinks de uma
rede própria ou de outro provedor aceito por meio de uma conexão southbound
(`network_connections`). Os tipos suportados são:

- `chirpstack`
- `ttn`
- `everynet`
- `generic_ingest` — ingestão HTTP genérica, sem provisionamento de devices
  nem downlinks pelo provedor.

A ingestão usa uma rota dedicada no `control_api`, roteada pelo gateway:

```text
POST /api/v1/ingest/v1/{provider_type}/{connection_id}
Authorization: Bearer linx_ingest_...
```

O token é autenticado por conexão (`linx_ingest_...`), nunca por JWT de
usuário; a resposta aceita é `202 {"accepted": true, "event_id": "..."}`. O
`dev_eui` enviado precisa pertencer à aplicação e estar vinculado à conexão
southbound correta. Detalhes de payload, erros e exemplo `curl` estão no
[Guia de integração](../api-externa/integration-guide.md#10-ingestao-southbound-e-modo-infraheadless).

### Criar e rotacionar o token de ingestão

A conexão é criada e gerenciada no console, em **Aplicações → [sua aplicação]
→ Integrações → Conexões de rede**, ou pelas rotas JWT do `control_api`:

- `POST /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections`
- `GET /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections`
- `POST /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections/{connection_id}/rotate-ingest-token`
- `DELETE /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections/{connection_id}`

O `ingest_token` completo é exibido **uma única vez**, na criação ou na
rotação, e não volta na listagem. É um segredo único da conexão: guarde-o em
cofre de segredos e nunca o exponha no frontend, em logs, código ou no
navegador. A rotação invalida o token anterior. Segredos de configuração do
provedor (`api_key`, tokens) também são mascarados nas respostas.

## Contrato externo de `network_connections`: existente no `control_api`, ainda não roteado no edge

O `control_api` já implementa o contrato externo de conexões southbound sob
`/api/v1/ext/v1/apps/{app_id}/network-connections` com os escopos
`network:read` e `network:write` (ambos presentes na allowlist de escopos):

| Método | Rota (prefixo `/api/v1/ext/v1`) | Escopo |
| --- | --- | --- |
| `GET` | `/apps/{app_id}/network-connections` | `network:read` |
| `POST` | `/apps/{app_id}/network-connections` | `network:write` |
| `POST` | `/apps/{app_id}/network-connections/{connection_id}/rotate-ingest-token` | `network:write` |
| `DELETE` | `/apps/{app_id}/network-connections/{connection_id}` | `network:write` |

**Gap conhecido:** a API pública via `integration_edge` **ainda não roteia
esses endpoints** nem os publica no OpenAPI público (`/api/v1/ext/v1/openapi.json`
e `test_openapi.py`). Portanto, hoje `network_connections` **não está
disponível no edge público**; a gestão ocorre pelo console/JWT e o contrato
existe no `control_api`. Expor as rotas no `integration_edge` e atualizar
`test_openapi`/OpenAPI público é um follow-up separado.

Para autenticação, escopos, telemetria, webhooks, SSE e o exemplo de ingestão,
consulte:

- [Referência OpenAPI da API externa](../api-externa/openapi.md)
- [Guia de integração da API externa](../api-externa/integration-guide.md)
- [PRD da plataforma](../PRD_PLATAFORMA_IOT.md)
