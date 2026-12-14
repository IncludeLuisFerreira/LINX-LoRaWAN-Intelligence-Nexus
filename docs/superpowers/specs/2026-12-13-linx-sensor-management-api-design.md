# LINX as Sensor Hub — API de Gestão de Sensores para Plataformas Externas

**Data:** 2026-12-13
**Status:** Proposta para aprovação
**Relacionado:** #375 (API externa), #376 (adapters southbound), #401 (telemetria canônica)

## 1. Intenção

O LINX é a fonte da verdade dos sensores. Plataformas externas de IoT — dashboards, ERPs, apps de campo, automações — usam uma API pública para:

- cadastrar e editar sensores;
- escolher em qual provedor de rede o sensor será provisionado;
- consultar sensores e telemetria;
- enviar downlinks;
- receber eventos em tempo real.

O LINX provisiona o sensor no provedor escolhido (ChirpStack ou TTN) e mantém o vínculo entre o cadastro local e o device externo. A plataforma externa não precisa falar com ChirpStack/TTN diretamente.

## 2. Por quê

Hoje a API externa já lista, cria e exclui devices, mas:

- sempre usa a conexão default da aplicação (`device_service.py:95`);
- não expõe a conexão/provedor do sensor na resposta;
- não tem `GET` unitário nem `PATCH` de metadata;
- o provisionamento TTN está incompleto;
- a documentação externa descreve apenas o caminho ChirpStack.

Isso impede uma plataforma externa de gerenciar sensores de forma previsível em múltiplos provedores.

## 3. Goals

- API externa com CRUD de sensores: listar, obter, criar, atualizar metadata e excluir.
- Criação aceita `network_connection_id` opcional; sem ele, usa a conexão default da aplicação.
- Resposta do sensor inclui provedor, conexão e ID externo.
- Provisionamento real no provedor escolhido:
  - ChirpStack: comportamento atual preservado.
  - TTN: fluxo OTAA completo + webhook de uplink automático.
- Telemetria, SSE, downlinks e webhooks existentes continuam funcionando.
- Isolamento por API key, aplicação e escopo.

## 4. Non-goals

- Construir dashboard no LINX. Dashboards continuam sendo plataformas externas.
- Migrar sensor existente de um provedor para outro via `PATCH`. Troca de provedor = excluir + recriar.
- Provisionamento completo em Everynet. Nesta fase, Everynet e `generic_ingest` continuam somente ingestão; criação de sensor nesses provedores retorna erro claro.
- Importação em massa, CSV ou sincronização bidirecional.
- Webhook por sensor. O webhook TTN é por aplicação/conexão.
- UI nova para gestão externa; o contrato é a API.

## 5. Anti-goals

- Duplicar sensor silenciosamente quando o provedor externo já tem o DevEUI.
- Deixar sensor no banco local sem provisionamento correspondente no provedor.
- Expor `app_key`, `api_key` ou token de ingestão em respostas.
- Permitir que uma API key de uma aplicação acesse sensor/conexão de outra.

## 6. Abordagens consideradas

### A. LINX fonte da verdade + provisiona no provedor (escolhida)

Serviço externo cria/edita o sensor no LINX; LINX provisiona no provedor escolhido e entrega telemetria/downlinks. Mais poderoso e alinhado a “gerenciar sensores por endpoint”.

Trade-off: exige adapters completos e tratamento de falha parcial no provedor.

### B. LINX apenas catálogo/telemetria

Plataforma externa provisiona o device; LINX só guarda metadata e recebe telemetria.

Trade-off: mais simples, mas o serviço externo precisa falar ChirpStack/TTN e o LINX deixa de ser fonte da verdade.

### C. Sincronização bidirecional

LINX e plataforma externa espelham cadastros.

Trade-off: conflitos, deduplicação e reconciliação. Complexidade desproporcional nesta fase.

**Decisão:** A.

## 7. Contrato da API externa

Base: `/api/v1/ext/v1`. Autenticação: `Authorization: Bearer linx_live_...`.

### 7.1 Endpoints existentes preservados

| Método | Rota | Escopo |
|---|---|---|
| `GET` | `/apps/{app_id}/devices?skip=&limit=` | `devices:read` |
| `POST` | `/apps/{app_id}/devices` | `devices:write` |
| `DELETE` | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` |
| `POST` | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | `telemetry:read` |
| `GET` | `/apps/{app_id}/telemetry` | `telemetry:read` |
| `GET/POST` | `/apps/{app_id}/network-connections` | `network:read/write` |
| `POST` | `/apps/{app_id}/network-connections/{id}/rotate-ingest-token` | `network:write` |
| `DELETE` | `/apps/{app_id}/network-connections/{id}` | `network:write` |

### 7.2 Novos endpoints

| Método | Rota | Escopo | Comportamento |
|---|---|---|---|
| `GET` | `/apps/{app_id}/devices/{dev_eui}` | `devices:read` | Retorna um sensor; `404` se não existir na app. |
| `PATCH` | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` | Atualiza `nickname` e `sensor_type`; não altera provedor, DevEUI, JoinEUI ou AppKey. |

### 7.3 Filtros de listagem

`GET /apps/{app_id}/devices` ganha filtros opcionais:

- `network_connection_id`
- `provider_type`
- `sensor_type`
- `q` (busca por `dev_eui` ou `nickname`)

`skip`/`limit` permanecem.

### 7.4 Payload de criação

```json
{
  "dev_eui": "0011223344556677",
  "join_eui": "0000000000000000",
  "app_key": "00112233445566778899aabbccddeeff",
  "device_profile_id": "11111111-1111-1111-1111-111111111111",
  "network_connection_id": "22222222-2222-2222-2222-222222222222",
  "nickname": "Sensor solo 01",
  "sensor_type": "temperature"
}
```

Regras:

- `network_connection_id` opcional. Ausente → conexão default da app (comportamento atual).
- Presente → precisa existir, pertencer à app e estar `active`.
- `device_profile_id`:
  - obrigatório se provedor for `chirpstack`;
  - opcional/ignorado se provedor for `ttn`;
  - proibido se provedor for `everynet`/`generic_ingest` (provisionamento não suportado).
- `app_id` do corpo continua ignorado; vale o path/credencial.

### 7.5 Resposta do sensor

```json
{
  "id": "33333333-3333-3333-3333-333333333333",
  "dev_eui": "0011223344556677",
  "join_eui": "0000000000000000",
  "app_id": "44444444-4444-4444-4444-444444444444",
  "network_connection_id": "22222222-2222-2222-2222-222222222222",
  "provider_type": "ttn",
  "external_provider_device_id": "0011223344556677",
  "device_profile_id": null,
  "nickname": "Sensor solo 01",
  "sensor_type": "temperature",
  "telemetry_fields": [],
  "created_at": "2026-12-13T12:00:00Z",
  "updated_at": "2026-12-13T12:00:00Z"
}
```

`app_key` nunca aparece.

## 8. Fluxo de criação

1. Autenticar API key e exigir escopo `devices:write`.
2. Validar que `app_id` do path pertence à credencial.
3. Resolver conexão:
   - `network_connection_id` informado → validar app, status e provider;
   - ausente → conexão default da app.
4. Expandir `sensor_type` em `telemetry_field`.
5. Verificar duplicidade local por `dev_eui`.
6. Chamar `adapter.provision_device(device, app_key, connection)`.
7. Persistir `Device` com `network_connection_id` e `external_provider_device_id`.
8. Retornar `201`.

Falhas:

- Provedor não suporta provisionamento → `422`.
- Conexão inválida/de outra app → `404`/`422`.
- Perfil ChirpStack ausente/ inválido → `400`.
- Device já existe localmente → `409`.
- Device já existe no provedor → `409` com mensagem do provedor.
- Falha HTTP no provedor → `502`.

## 9. Fluxo de atualização

`PATCH` altera somente metadata local:

- `nickname`
- `sensor_type` (revalida o catálogo e substitui `telemetry_field`)

Não chama o provedor. Troca de conexão/provedor exige `DELETE` + `POST`.

## 10. Provisionamento TTN

Para provedor `ttn`, o adapter executa:

1. Identity Server: `POST /api/v3/applications/{app}/devices`
2. Join Server: `PUT /api/v3/js/applications/{app}/devices/{device_id}`
3. Network Server: `PUT /api/v3/ns/applications/{app}/devices/{device_id}`
4. Application Server: `PUT /api/v3/as/applications/{app}/devices/{device_id}`

`device_id = dev_eui.lower()`. Parâmetros LoRaWAN vêm da conexão:

- `frequency_plan_id` (default `AU_915_928_FSB_2`)
- `lorawan_version` (default `1.0.3`)
- `lorawan_phy_version` (default `1.0.3-a`)

Webhook TTN por conexão:

- `base_url = {LINX_PUBLIC_BASE_URL}/api/v1/ingest/v1/ttn`
- `uplink_message.path = /{connection_id}`
- `join_accept.path = /{connection_id}`
- header `Authorization: Bearer {ingest_token}`
- criado na criação da conexão, atualizado na rotação e removido no delete.

## 11. Matriz de provedores

| Provider | Provisiona | Remove | Downlink | Ingestão | Observação |
|---|---|---|---|---|---|
| `chirpstack` | sim | sim | sim | sim | comportamento atual |
| `ttn` | sim | sim | sim | sim | OTAA completo + webhook |
| `everynet` | não | não | sim (mínimo) | sim | provisionamento fora de escopo |
| `generic_ingest` | não | não | não | sim | apenas ingestão |

## 12. Segurança

- API keys com escopos; `devices:write` obrigatório para mutações.
- Isolamento por app: conexão, device e telemetria sempre filtrados por `app_id`.
- `app_key` write-only; nunca retornado.
- `api_key` de conexão mascarado.
- Auditoria de toda requisição externa já existente.
- Rate limit no `integration_edge` já existente.

## 13. Impacto técnico

- `linx_shared/schemas/device.py`: `network_connection_id`, `provider_type`, `external_provider_device_id`.
- `linx_shared/models/device.py`: já possui os campos; sem migração para isso.
- `control_api/services/device_service.py`: resolver conexão explícita e validar provider.
- `control_api/routes/external/devices.py`: `GET` unitário, `PATCH`, filtros.
- `control_api/providers/ttn_adapter.py`: provisionamento OTAA completo + webhook.
- `linx_shared/schemas/network_connection.py`: parâmetros LoRaWAN TTN.
- `integration_edge`: rotas proxy para `GET`/`PATCH` de device.
- Frontend existente não é obrigatório para esta entrega; API é o contrato.
- Docs: `docs/api-externa/integration-guide.md` e `openapi.md`.

## 14. Critérios de aceite

- Serviço externo cria sensor com `network_connection_id` TTN e o device aparece nos quatro registries da TTN.
- Webhook TTN é criado automaticamente e um uplink chega ao LINX como evento canônico.
- `GET /devices/{dev_eui}` retorna conexão/provedor.
- `PATCH` altera `nickname`/`sensor_type` sem chamar provedor.
- Listagem filtra por conexão/provedor/tipo.
- API key de outra app não acessa sensor/conexão alheia.
- ChirpStack continua passando nos testes atuais.

## 15. Decisões deixadas ao builder

- Nome exato do campo de resumo de conexão (`provider_type` direto vs objeto `network_connection`). Recomendação: `provider_type` + `network_connection_id` para contrato enxuto.
- Paginação/filtros adicionais: manter `skip/limit` e os filtros listados.
- Estratégia de compensação se o commit local falhar após provisionar no provedor: manter semântica atual e documentar; não deletar device do provedor em corrida.
