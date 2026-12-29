# Guia de integração da API externa

Este guia descreve a API headless do Linx para integrações servidor-a-servidor e
para aplicações web. Ele cobre autenticação por API key, quickstart REST,
telemetria (consulta histórica e stream SSE), webhooks assinados, paginação,
limites e códigos de erro.

- **Base URL:** `https://api.seudominio.com` (use o domínio do seu ambiente)
- **Prefixo da API:** `/api/v1/ext/v1`
- **Formato:** JSON (`Content-Type: application/json`)
- **OpenAPI:** `GET /api/v1/ext/v1/openapi.json` — veja a
  [referência OpenAPI](openapi.md)

> A API é versionada pelo prefixo `/v1`. Mudanças incompatíveis criarão um novo
> prefixo; campos novos podem ser adicionados a respostas existentes.

## 1. Autenticação por API key

### 1.1 Onde criar a chave

No console do Linx, abra **Aplicações → [sua aplicação] → Integrações → API
Keys** e clique em **Nova chave**. Selecione um nome, a validade (opcional) e os
escopos. Credenciais e conexões são gerenciadas **somente** pelo console/JWT,
nunca pela própria API externa: uma API key não cria, lista nem rotaciona
chaves ou conexões.

> Para provisionar um cliente novo sem console (modalidade, plano, aplicação,
> credencial e conexão southbound opcional), use o
> [onboarding self-service](#11-onboarding-self-service-saas-e-infraheadless)
> com JWT de owner ou `X-Service-Token` ops. Não existe chave bootstrap
> pública.

A chave completa tem o formato:

```text
linx_live_<43 caracteres base64url>
```

Ela é exibida **uma única vez**, na criação ou na rotação. O Linx armazena apenas
o hash; não é possível recuperar a chave depois. Guarde-a em um cofre de
segredos (AWS Secrets Manager, Vault, variável de ambiente secreta) e nunca em
código, `localStorage` ou cookie.

Cada chave pertence a **uma aplicação**. O `app_id` do path precisa ser o mesmo
da chave; qualquer divergência responde `404` sem revelar a existência de outra
aplicação.

### 1.2 Como enviar

```http
Authorization: Bearer linx_live_...
```

```bash
export LINX_API_KEY="linx_live_..."
export LINX_APP_ID="00000000-0000-0000-0000-000000000000"
export LINX_API="https://api.seudominio.com/api/v1/ext/v1"

curl -sS "$LINX_API/apps/$LINX_APP_ID" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

Regras:

- Use sempre o header `Authorization`. A API key **nunca** é aceita na query
  string (a única exceção é o ticket efêmero do SSE, descrito na §4.2).
- Requisições sem header, com formato inválido, chave revogada ou expirada
  recebem `401`.
- A chave não gerencia credenciais: para criar/rotacionar chaves use o console.

### 1.3 Escopos

| Escopo | Permite |
|---|---|
| `apps:read` | Consultar a aplicação |
| `devices:read` | Listar dispositivos |
| `devices:write` | Criar e excluir dispositivos |
| `alerts:read` | Listar alertas |
| `downlinks:write` | Enfileirar downlinks |
| `telemetry:read` | Consultar histórico, abrir stream e emitir tickets |
| `webhooks:read` | Listar webhooks e entregas |
| `webhooks:write` | Criar, editar e excluir webhooks |
| `network:read` | Listar conexões southbound (contrato no `control_api`; ainda não roteado no edge público) |
| `network:write` | Criar, excluir e rotacionar token de conexões southbound (contrato no `control_api`; ainda não roteado no edge público) |

Escopos de escrita (`devices:write`, `downlinks:write`, `webhooks:write`,
`network:write`) exigem seleção explícita. Uma rota chamada sem o escopo
necessário responde `403 {"detail":"Insufficient scope"}`. Aplique o menor
privilégio possível.

> **Gap de `network-connections`:** as rotas
> `/api/v1/ext/v1/apps/{app_id}/network-connections` existem no `control_api`
> com `network:read`/`network:write`, mas o `integration_edge` ainda não as
> expõe nem as publica no OpenAPI público. Use o console/JWT para criar e
> rotacionar conexões; a exposição no edge é um follow-up separado.

## 2. Quickstart

Os exemplos abaixo assumem as variáveis `LINX_API`, `LINX_API_KEY` e
`LINX_APP_ID` definidas acima.

### 2.1 Consultar a aplicação

```bash
curl -sS "$LINX_API/apps/$LINX_APP_ID" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

```json
{
  "name": "Fazenda Norte",
  "description": "Sensores de solo",
  "id": "00000000-0000-0000-0000-000000000000",
  "created_at": "2026-01-10T12:00:00Z",
  "updated_at": "2026-01-10T12:00:00Z"
}
```

### 2.2 Criar um dispositivo

O `device_profile_id` é obtido no console da aplicação (perfil LoRaWAN). O
`app_id` do corpo é opcional e ignorado: vale sempre o `app_id` do path/chave.

```bash
curl -sS -X POST "$LINX_API/apps/$LINX_APP_ID/devices" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "dev_eui": "0011223344556677",
    "join_eui": "0000000000000000",
    "app_key": "00112233445566778899aabbccddeeff",
    "device_profile_id": "11111111-1111-1111-1111-111111111111",
    "nickname": "Sensor solo 01"
  }'
```

Resposta `201`:

```json
{
  "id": "22222222-2222-2222-2222-222222222222",
  "dev_eui": "0011223344556677",
  "app_id": "00000000-0000-0000-0000-000000000000",
  "join_eui": "0000000000000000",
  "device_profile_id": "11111111-1111-1111-1111-111111111111",
  "nickname": "Sensor solo 01",
  "created_at": "2026-01-10T12:05:00Z",
  "updated_at": "2026-01-10T12:05:00Z"
}
```

Regras de validação: `dev_eui`/`join_eui` são 16 dígitos hexadecimais e
`app_key` tem 32 dígitos hexadecimais. Perfil inexistente → `400`; `dev_eui`
já cadastrado → `409`; falha no provisionamento ChirpStack → `502`.

### 2.3 Listar dispositivos

```bash
curl -sS "$LINX_API/apps/$LINX_APP_ID/devices?skip=0&limit=50" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

A resposta é uma lista JSON de dispositivos no mesmo formato do item criado
acima. A ordenação é por `created_at` e `id`.

### 2.4 Listar alertas

```bash
curl -sS "$LINX_API/apps/$LINX_APP_ID/alerts?limit=20" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

```json
[
  {
    "id": "33333333-3333-3333-3333-333333333333",
    "rule_id": "44444444-4444-4444-4444-444444444444",
    "dev_eui": "0011223344556677",
    "triggered_at": "2026-01-10T13:00:00Z",
    "message": "Temperatura acima de 40 °C",
    "notified": true
  }
]
```

### 2.5 Enviar um downlink

O `payload` é **base64** do conteúdo binário (até 242 bytes decodificados). O
`f_port` padrão é `1` (faixa `1–223`) e `confirmed` padrão é `false`.

```bash
curl -sS -X POST \
  "$LINX_API/apps/$LINX_APP_ID/devices/0011223344556677/downlinks" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"payload":"AQIDBA==","f_port":10,"confirmed":false}'
```

Resposta `202`:

```json
{"status": "queued"}
```

O downlink é enfileirado no ChirpStack; `202` indica aceitação, não entrega no
dispositivo.

### 2.6 Excluir um dispositivo (opcional)

```bash
curl -sS -X DELETE \
  "$LINX_API/apps/$LINX_APP_ID/devices/0011223344556677" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -i
```

Sucesso: `204 No Content`. Dispositivo inexistente: `404`.

## 3. Consulta histórica de telemetria

A consulta histórica é servida pelo `telemetry_edge` do tenant, que lê o
TimescaleDB local da aplicação (não existe mais store central). Use-a para
backfill, relatórios e replay; para tempo real use o stream SSE (§4).

Telemetria ingerida pela API externa (providers TTN, Everynet e generic via
`POST /api/v1/ingest/v1/{provider_type}/{connection_id}`) e pelo caminho
ChirpStack chega ao mesmo store local, stream e webhooks do tenant: o
`telemetry_consumer` persiste a ingestão no TimescaleDB local e o
`telemetry_edge` do tenant consome a fila própria
`linx.telemetry.{app_id}.edge` (ligada ao exchange bruto
`linx.telemetry.{app_id}` e à exchange canônica por tenant
`linx.telemetry.{app_id}.events`) apenas para fan-out ao vivo (SSE/webhooks). O
`payload` dos eventos canônicos traz o `decoded` do provider mais as chaves de
proveniência `payload_raw`, `provider` e `network_connection_id`; `event_type`
segue o mesmo vocabulário do caminho ChirpStack (`up`, `join`, `status`).

### 3.1 Endpoints e parâmetros

| Endpoint | Retorna |
|---|---|
| `GET /apps/{app_id}/devices/{dev_eui}/telemetry` | Telemetria de um device |
| `GET /apps/{app_id}/telemetry` | Telemetria de todos os devices da aplicação |

| Query | Descrição |
|---|---|
| `from` | Início, ISO-8601 (ex.: `2026-01-10T00:00:00Z`) |
| `to` | Fim, ISO-8601 |
| `limit` | Itens por página; padrão e máximo `100` |
| `before` | Cursor opaco retornado em `next_before` |

```bash
curl -sS \
  "$LINX_API/apps/$LINX_APP_ID/telemetry?from=2026-01-10T00:00:00Z&to=2026-01-11T00:00:00Z&limit=100" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

```json
{
  "items": [
    {
      "app_id": "00000000-0000-0000-0000-000000000000",
      "dev_eui": "0011223344556677",
      "event_type": "up",
      "timestamp": "2026-01-10T12:30:00+00:00",
      "payload": {"temperature": 23.5, "humidity": 61},
      "rssi": -87,
      "snr": 9.5
    }
  ],
  "next_before": "2026-01-10T12:30:00+00:00|0011223344556677|up",
  "has_more": true
}
```

`has_more` indica que a página veio cheia e provavelmente há mais dados. Para
continuar, envie `before=<next_before>`; `next_before` é `null` quando não há
itens.

### 3.2 Paginação com cursor (Python)

```python
import os
import requests

API = os.environ["LINX_API"]
APP_ID = os.environ["LINX_APP_ID"]
HEADERS = {"Authorization": f"Bearer {os.environ['LINX_API_KEY']}"}

url = f"{API}/apps/{APP_ID}/telemetry"
params = {
    "from": "2026-01-10T00:00:00Z",
    "to": "2026-01-11T00:00:00Z",
    "limit": 100,
}

while True:
    response = requests.get(url, headers=HEADERS, params=params, timeout=30)
    response.raise_for_status()
    page = response.json()
    for item in page["items"]:
        print(item["timestamp"], item["dev_eui"], item["payload"])
    if not page["has_more"] or not page["next_before"]:
        break
    params["before"] = page["next_before"]
```

### 3.3 Paginação com cursor (JavaScript)

```js
async function fetchHistory() {
  const base = `${process.env.LINX_API}/apps/${process.env.LINX_APP_ID}/telemetry`;
  const params = new URLSearchParams({
    from: '2026-01-10T00:00:00Z',
    to: '2026-01-11T00:00:00Z',
    limit: '100',
  });

  while (true) {
    const response = await fetch(`${base}?${params}`, {
      headers: { Authorization: `Bearer ${process.env.LINX_API_KEY}` },
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const page = await response.json();

    for (const item of page.items) {
      console.log(item.timestamp, item.dev_eui, item.payload);
    }
    if (!page.has_more || !page.next_before) break;
    params.set('before', page.next_before);
  }
}
```

## 4. Stream SSE em tempo real

O endpoint `GET /apps/{app_id}/stream` entrega eventos
`text/event-stream`. Cada evento tem:

```text
id: 1768000200000-0
event: up
data: {"app_id":"00000000-0000-0000-0000-000000000000","cursor":"2026-01-10T12:30:00+00:00|0011223344556677|up","dev_eui":"0011223344556677","event_type":"up","payload":{"temperature":23.5},"timestamp":"2026-01-10T12:30:00+00:00","rssi":-87,"snr":9.5,"envelope_id":null}
```

O `id` SSE é o **stream ID puro** do Redis Stream durável da aplicação
(`<ms>-<seq>`, monotónico mas não contíguo). O campo `cursor` do JSON `data`
é o cursor composto `timestamp|dev_eui|event_type` usado pelo backfill do
store local e para deduplicação no cliente. Eventos recuperados apenas do
store (já podados do stream) são emitidos **sem `id:`**; use o `cursor` do
payload para retomada. O stream Redis tem retenção curta
configurável (`STREAM_MAXLEN`, padrão 1000 eventos); o TimescaleDB local do
tenant é a **fonte de verdade**. Eventos já podados do stream são recuperados
do store durante o backfill, e a consulta histórica (§3) cobre janelas maiores.

A cada ~20 segundos sem eventos o servidor envia um comentário de heartbeat
`: ping`. Configure timeouts do seu cliente (e de proxies) acima desse
intervalo. Ao usar um proxy reverso próprio, desative buffering
(`proxy_buffering off` no nginx).

### 4.1 Servidor-a-servidor com Bearer

```bash
curl -N -sS "$LINX_API/apps/$LINX_APP_ID/stream" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Accept: text/event-stream"
```

Python (streaming com `requests`):

```python
import json
import os
import requests

response = requests.get(
    f"{os.environ['LINX_API']}/apps/{os.environ['LINX_APP_ID']}/stream",
    headers={
        "Authorization": f"Bearer {os.environ['LINX_API_KEY']}",
        "Accept": "text/event-stream",
    },
    stream=True,
    timeout=(10, 60),
)

for raw_line in response.iter_lines(decode_unicode=True):
    if not raw_line or raw_line.startswith(":") or raw_line.startswith("id:"):
        continue
    if raw_line.startswith("data:"):
        event = json.loads(raw_line.removeprefix("data:").strip())
        print(event["timestamp"], event["dev_eui"], event["payload"])
```

Node.js 18+ (fetch com body em stream):

```js
const response = await fetch(
  `${process.env.LINX_API}/apps/${process.env.LINX_APP_ID}/stream`,
  {
    headers: {
      Authorization: `Bearer ${process.env.LINX_API_KEY}`,
      Accept: 'text/event-stream',
    },
  },
);
if (!response.ok) throw new Error(`HTTP ${response.status}`);

const decoder = new TextDecoder();
let buffer = '';
for await (const chunk of response.body) {
  buffer += decoder.decode(chunk, { stream: true });
  let boundary;
  while ((boundary = buffer.indexOf('\n\n')) !== -1) {
    const frame = buffer.slice(0, boundary);
    buffer = buffer.slice(boundary + 2);
    const data = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trim())
      .join('\n');
    if (data) console.log(JSON.parse(data));
  }
}
```

### 4.2 Browser com ticket efêmero

`EventSource` não permite enviar headers. Por isso o browser troca a API key
por um **ticket efêmero** (JWT de curta duração, padrão 60 s), e usa apenas o
ticket na URL. A API key nunca entra na query string.

1. Obtenha o ticket com a API key (server-side ou via chamada autenticada):

```bash
curl -sS -X POST "$LINX_API/apps/$LINX_APP_ID/stream/tickets" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

```json
{"ticket": "eyJhbGciOiJIUzI1NiIs...", "expires_in": 60}
```

2. Abra o `EventSource` com `?ticket=`:

```js
const ticketResponse = await fetch(
  `/api/v1/ext/v1/apps/${appId}/stream/tickets`,
  {
    method: 'POST',
    headers: { Authorization: `Bearer ${apiKeyFromYourBackend}` },
  },
);
const { ticket } = await ticketResponse.json();

const source = new EventSource(
  `/api/v1/ext/v1/apps/${appId}/stream?ticket=${encodeURIComponent(ticket)}`,
);

source.addEventListener('up', (message) => {
  console.log(JSON.parse(message.data));
});

source.onerror = () => {
  // O ticket expirou ou a conexão caiu: obtenha outro e reconecte.
  source.close();
  reconnectWithFreshTicket();
};
```

> Em produção, não exponha a API key no browser. Faça a emissão do ticket em
> um endpoint do **seu backend** e entregue apenas o ticket ao frontend.

### 4.3 Retomada com `Last-Event-ID` e `event: gap`

`Last-Event-ID` aceita, por ordem de preferência:

1. **Stream ID puro** (recomendado): o valor recebido em `id:` (ex.:
   `1768000200000-0`). O servidor assina o stream a partir desse ID antes do
   replay, captura um watermark imutável e faz backfill ASC paginado do store
   até esse watermark, bufferizando o live e deduplicando por stream ID e
   cursor composto (o stream tem precedência).
2. **Cursor legado composto** `timestamp|dev_eui|event_type`, estritamente
   exclusivo: retoma eventos com cursor composto posterior.
3. **Timestamp puro** (legado somente-timestamp), semântica **exclusiva**:
   retoma apenas eventos com `timestamp` estritamente posterior ao valor;
   eventos no mesmo instante **não** são incluídos. Para retomar dentro do
   mesmo timestamp use o cursor composto ou o stream ID.

Um `Last-Event-ID` malformado responde `400`. O replay é limitado por páginas
(`STREAM_BACKFILL_MAX_PAGES`) e timeout (`STREAM_BACKFILL_TIMEOUT_SECONDS`). Se
o último ID lido ficou atrás do primeiro evento ainda retido no stream (trim)
ou se o backfill excedeu o limite, o servidor emite um frame **sem `id:`**:

```text
event: gap
data: {"reason":"trimmed","last_id":"1768000200000-0","oldest_id":"1768000300000-0","cursor":"2026-01-10T12:30:00+00:00|0011223344556677|up"}
```

`reason` é `trimmed` ou `backfill_limit`. Ao receber `event: gap`, o cliente
deve consultar a histórica (§3) para preencher a janela ausente e pode
reconectar com o último `id` recebido. O stream é **at-least-once**: faça
deduplicação por `id`/`cursor` no cliente. Overflow do buffer de replay também
emite `gap` (`backfill_limit`) e encerra a subscrição para o cliente reconectar.

- `EventSource` do browser envia `Last-Event-ID` automaticamente ao reconectar.
- Clientes HTTP manuais devem enviar o header:

```bash
curl -N -sS "$LINX_API/apps/$LINX_APP_ID/stream" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Last-Event-ID: 1768000200000-0"
```

> O WebSocket do `telemetry_consumer` (broadcaster em memória) não faz parte
> deste contrato; a migração para Redis Streams está registada como follow-up
> em `docs/superpowers/specs/2026-12-28-447-sse-reliable-design.md`.

## 5. Webhooks

Webhooks entregam eventos de telemetria em tempo real para um endpoint HTTP seu.
A entrega é **at-least-once**, assinada e com retry. Um crash do worker pode
reentregar o mesmo evento; deduplique por `X-Linx-Event-Id`. A fila e a DLQ
são isoladas por aplicação e possuem tetos de tamanho e idade configuráveis.

### 5.1 Registrar um endpoint

```bash
curl -sS -X POST "$LINX_API/apps/$LINX_APP_ID/webhooks" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://integrador.example.com/linx","events":["up","join"],"enabled":true}'
```

```json
{
  "id": "55555555-5555-5555-5555-555555555555",
  "application_id": "00000000-0000-0000-0000-000000000000",
  "url": "https://integrador.example.com/linx",
  "events": ["up", "join"],
  "enabled": true,
  "created_at": "2026-01-10T12:00:00Z",
  "updated_at": "2026-01-10T12:00:00Z",
  "secret": "whsec_..."
}
```

- `events` é a allowlist de `event_type` (ex.: `up`, `join`, `ack`). O padrão é
  `["up"]`; o curinga `"*"` assina todos os eventos.
- `enabled` é `true` por padrão.
- O `secret` aparece **somente** nesta resposta. Guarde-o no seu cofre de
  segredos; ele é usado para verificar a assinatura. Não há como recuperá-lo
  depois.

A listagem (`GET /apps/{app_id}/webhooks`) e as demais respostas nunca incluem o
segredo.

### 5.2 Gerenciar endpoints

| Operação | Requisição |
|---|---|
| Listar | `GET /apps/{app_id}/webhooks?skip=0&limit=100` |
| Editar | `PATCH /apps/{app_id}/webhooks/{webhook_id}` com `url`, `events` e/ou `enabled` |
| Excluir | `DELETE /apps/{app_id}/webhooks/{webhook_id}` → `204` |
| Entregas | `GET /apps/{app_id}/webhooks/{webhook_id}/deliveries?skip=0&limit=100` |
| Rotacionar segredo | `POST /apps/{app_id}/webhooks/{webhook_id}/rotate-secret` → `200` (exige `webhooks:write`; `409` se janela ativa) |
| Replay manual | `POST /apps/{app_id}/webhooks/{webhook_id}/deliveries/{delivery_id}/replay` → `202` (exige `webhooks:write`; aceita `Idempotency-Key`) |
| Dead-letter queue | `GET /apps/{app_id}/webhooks/{webhook_id}/dlq` (exige `webhooks:read`) |

Exemplo de edição:

```bash
curl -sS -X PATCH "$LINX_API/apps/$LINX_APP_ID/webhooks/$WEBHOOK_ID" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"enabled":false}'
```

### 5.3 Payload e headers

O corpo é JSON com o envelope de telemetria:

```json
{
  "app_id": "00000000-0000-0000-0000-000000000000",
  "dev_eui": "0011223344556677",
  "event_type": "up",
  "payload": {"temperature": 23.5},
  "timestamp": "2026-01-10T12:30:00+00:00",
  "rssi": -87,
  "snr": 9.5,
  "envelope_id": null
}
```

Headers enviados:

| Header | Conteúdo |
|---|---|
| `Content-Type` | `application/json` |
| `X-Linx-Signature` | `t=<unix>,key_id=<atual>,v1=<hmac_atual>`; durante rotação também `,v2=<hmac_anterior>` |
| `X-Linx-Event` | Tipo do evento (`up`, `join`, ...) |
| `X-Linx-Event-Id` | UUID idempotente do evento |
| `X-Linx-Delivery-Id` | UUID estável da entrega (igual entre retries); alias legado `X-Linx-Delivery` |
| `X-Linx-Attempt` | Número da tentativa (1, 2, ...) |

### 5.4 Verificar a assinatura (obrigatório)

A assinatura segue o padrão Stripe:

```text
v1 = HMAC-SHA256(secret_atual, t + "." + corpo_cru)
v2 = HMAC-SHA256(secret_anterior, t + "." + corpo_cru)  # só na janela de rotação
X-Linx-Signature: t=<t>,key_id=<atual>,v1=<v1>[,v2=<v2>]
```

Regras:

1. Use o **corpo cru** (bytes recebidos), nunca o JSON re-serializado.
2. Extraia `t`, `key_id`, `v1` e, se presente, `v2` do header.
3. Calcule o HMAC-SHA256 com seu segredo atual e, durante a janela de
   rotação (24h configurável), também com o segredo anterior.
4. Compare `v1`/`v2` em tempo constante.
5. Rejeite `t` fora de uma tolerância (ex.: 5 minutos) para limitar replay.
6. Só processe o evento após validar a assinatura.

Use `POST .../rotate-secret` para gerar um novo segredo; a resposta traz o
novo `secret` uma única vez (`Cache-Control: no-store`). O segredo anterior
continua aceito como `v2` até `previous_secret_expires_at` (24h). Uma nova
rotação durante a janela ativa responde `409`.

Python (FastAPI/Flask, corpo cru):

```python
import hashlib
import hmac
import time


def verify_linx_signature(
    current_secret: str,
    previous_secret: str | None,
    raw_body: bytes,
    header: str,
) -> bool:
    parts = dict(
        part.split("=", 1) for part in header.split(",") if "=" in part
    )
    timestamp = int(parts.get("t", "0"))
    signatures = [parts.get("v1", ""), parts.get("v2", "")]
    if not any(signatures) or abs(time.time() - timestamp) > 300:
        return False
    secrets = [current_secret] + ([previous_secret] if previous_secret else [])
    for secret in secrets:
        expected = hmac.new(
            secret.encode("utf-8"),
            f"{timestamp}.".encode("utf-8") + raw_body,
            hashlib.sha256,
        ).hexdigest()
        for candidate in signatures:
            if candidate and hmac.compare_digest(expected, candidate):
                return True
    return False


# Exemplo (FastAPI):
# @app.post("/linx")
# async def receive(request: Request):
#     raw = await request.body()
#     if not verify_linx_signature(SECRET, raw, request.headers["X-Linx-Signature"]):
#         raise HTTPException(status_code=401, detail="Invalid signature")
#     ...
```

Node.js/Express:

```js
const crypto = require('node:crypto');

function verifyLinxSignature(secret, rawBody, header) {
  const parts = Object.fromEntries(
    header.split(',').map((part) => part.split('=')),
  );
  const timestamp = Number(parts.t || 0);
  const signature = parts.v1 || '';
  if (!signature || Math.abs(Date.now() / 1000 - timestamp) > 300) {
    return false;
  }

  const expected = crypto
    .createHmac('sha256', secret)
    .update(`${timestamp}.`)
    .update(rawBody)
    .digest('hex');

  const a = Buffer.from(expected, 'hex');
  const b = Buffer.from(signature, 'hex');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// app.use(express.raw({ type: 'application/json' }));
// app.post('/linx', (req, res) => {
//   if (!verifyLinxSignature(SECRET, req.body, req.get('X-Linx-Signature'))) {
//     return res.status(401).send('Invalid signature');
//   }
//   res.status(200).send('ok');
// });
```

### 5.5 Idempotência

O mesmo evento pode ser entregue mais de uma vez (retry, reconexão do worker,
falha de rede). Use `X-Linx-Event-Id` como chave de deduplicação:

```text
chave_idempotencia = X-Linx-Event-Id
```

- Persista os IDs processados (banco/Redis) por uma janela compatível com seus
  retries.
- Se o ID já foi processado, responda `2xx` sem repetir o efeito colateral.
- `X-Linx-Delivery-Id` é estável entre retries do mesmo evento/endpoint e pode
  ser usado para rastreio (`X-Linx-Delivery` é mantido como alias legado).

Fluxo recomendado: valide a assinatura → deduplique por `X-Linx-Event-Id` →
persista/enfileire o evento → responda `2xx` rapidamente. Processe o trabalho
pesado de forma assíncrona.

### 5.6 Retry, backoff e limites

- Uma resposta `2xx` em até 10 segundos é considerada sucesso.
- `5xx`, `408`, `429`, timeout ou erro de rede agenda retry com backoff
  exponencial: aproximadamente **5 s, 25 s, 2 min, 10 min, 30 min, 1 h, 2 h,
  4 h** (máximo de **8 tentativas**).
- `4xx` permanente (exceto `408`/`429`) vai direto para `dead` e para a DLQ.
- Após a última tentativa, a entrega é marcada como `dead` e aparece na DLQ.
  O replay manual é assíncrono (`202` com `replay_id` e nova entrega); a
  entrega original `dead` permanece imutável no histórico.
- Entregas são isoladas por endpoint e por aplicação: a falha de um webhook não
  afeta o stream nem os demais webhooks.
- Consulte o histórico em `GET /apps/{app_id}/webhooks/{webhook_id}/deliveries`.
  Cada item traz `status` (`pending`, `success`, `failed`, `dead`), `attempts`,
  `last_status_code`, `last_error`, `next_attempt_at`, `created_at` e
  `completed_at`.
- Responda rápido. Se seu processamento é lento, devolva `2xx` e enfileire.

Recomendações de produção: endpoint HTTPS público, validação de assinatura,
idempotência, timeout curto no seu lado e monitoramento de entregas `dead`.

## 6. Paginação

A API usa dois estilos, conforme o recurso:

| Recurso | Estilo | Parâmetros |
|---|---|---|
| Devices, alerts, webhooks, deliveries | Offset | `skip` (padrão `0`), `limit` (padrão/máx. `100`) |
| Telemetria histórica | Cursor | `limit`, `before` |

Exemplo offset:

```bash
curl -sS "$LINX_API/apps/$LINX_APP_ID/devices?skip=100&limit=100" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

A resposta de listas offset é um array JSON; continue enquanto a página vier
cheia. A telemetria retorna `{items, next_before, has_more}` (§3.1).

## 7. Rate limit

O limite padrão é de **60 requisições por minuto por credencial**, em janela
deslizante. Cada resposta inclui:

| Header | Significado |
|---|---|
| `X-RateLimit-Limit` | Limite da janela |
| `X-RateLimit-Remaining` | Requisições restantes |
| `X-RateLimit-Reset` | Segundos até a janela liberar |

Ao exceder, a resposta é `429`:

```json
{"detail": "Rate limit exceeded"}
```

Com `Retry-After` (segundos) e os headers `X-RateLimit-*`. Aguarde o intervalo
indicado e aplique backoff com jitter; não faça retry imediato em loop.

Se o serviço de rate limit estiver indisponível, a API responde `503
{"detail":"Rate limit unavailable"}` (fail-closed) em vez de liberar tráfego
sem limite.

## 8. Códigos de erro

| Status | Quando | `detail` típico |
|---|---|---|
| `400` | Payload inválido, timestamp/cursor inválido, base64 inválido, perfil inexistente | `Invalid from`, `Invalid cursor`, `payload must be valid base64`, `Device profile not found for this tenant!` |
| `401` | Chave ausente, malformada, inválida, revogada ou expirada; ticket inválido | `Invalid API key`, `Invalid stream ticket` |
| `403` | Chave válida sem o escopo da rota | `Insufficient scope` |
| `404` | App divergente da chave, dispositivo/webhook inexistente | `Application not found!`, `Device not found!`, `Webhook not found!` |
| `409` | Conflito ao criar dispositivo já existente | `Device already exists!` |
| `422` | Corpo/query fora do schema (FastAPI) | detalhes de validação |
| `429` | Rate limit excedido | `Rate limit exceeded` |
| `502` | Falha no upstream (ChirpStack/backends) | `Failed to ...` |
| `503` | Dependência indisponível (rate limit, validação, store) | `... unavailable` |

Erros de aplicação seguem o formato:

```json
{"detail": "mensagem legível"}
```

O `404` para app divergente é intencional: a API não confirma a existência de
recursos de outra aplicação.

## 9. Boas práticas de segurança

- Guarde API keys e segredos de webhook apenas no servidor, em cofre de
  segredos. Nunca em repositório, log, `localStorage` ou cookie.
- Use o menor escopo possível e uma chave por integração, para revogar sem
  afetar as demais.
- Rotacione chaves periodicamente; a rotação invalida a anterior e mostra a nova
  uma única vez.
- Sempre valide `X-Linx-Signature` com o corpo cru e compare em tempo constante.
- Deduplicate webhooks por `X-Linx-Event-Id`.
- Use TLS, monitore `401`/`403`/`429` e limite quem pode criar credenciais no
  console.
- A API key não é aceita em query string; para SSE no browser use somente o
  ticket efêmero.

## 10. Ingestão southbound e modo Infra/headless

No modo **Infra/headless**, o cliente consome a plataforma pela API externa,
webhooks e SSE da mesma aplicação, sobre a mesma base de gateways
compartilhados → ChirpStack → MQTT → `routing` → RabbitMQ da LINX. Ele também
pode conectar uma **rede própria ou outro provedor aceito** por meio de uma
conexão southbound (`network_connections`) e enviar uplinks à rota de ingestão.

### 10.1 Provedores aceitos e vínculo de dispositivo

Os `provider_type` suportados são `chirpstack`, `ttn`, `everynet` e
`generic_ingest`. Para rede própria sem Network Server compatível, use
`generic_ingest` (ingestão HTTP genérica; esse adapter não provisiona devices
nem envia downlinks).

O `dev_eui` enviado precisa existir na aplicação e estar vinculado à conexão
southbound correta. Uplinks de device vinculado a outra conexão, de outra
aplicação ou não vinculados respondem `404`. O evento canônico normalizado publicado no
RabbitMQ (`CanonicalUplinkEvent`, na exchange `tenant.{app_id}.canonical`) contém
`event_id`, `app_id`, `dev_eui`, `timestamp`, `payload_raw`, `decoded`,
`radio`, `provider`, `network_connection_id` e o campo `event`
(`uplink`, `join` ou `status`, conforme o provedor).

### 10.2 Criar e rotacionar o token de ingestão

Crie a conexão no console em **Aplicações → [sua aplicação] → Integrações →
Conexões de rede** (provedor, nome, configuração e conexão padrão). A criação e
a rotação também estão disponíveis por JWT no `control_api`:

```text
POST /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections
GET  /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections
POST /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections/{connection_id}/rotate-ingest-token
DELETE /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections/{connection_id}
```

O `ingest_token` tem o formato `linx_ingest_...` e aparece **uma única vez**,
na criação ou na rotação. Ele é um segredo único da conexão: guarde-o em cofre
de segredos e nunca o exponha no frontend, em logs, código ou no navegador.
Rotacionar invalida o token anterior; a listagem mascara segredos de
configuração (`api_key`, tokens). As rotas externas de `network-connections`
existem no `control_api`, mas **ainda não são roteadas pelo `integration_edge`**
(gap documentado na [referência OpenAPI](openapi.md)); por isso a gestão hoje é
pelo console/JWT, não pela API key externa.

### 10.3 Endpoint de ingestão

```text
POST https://api.seudominio.com/api/v1/ingest/v1/{provider_type}/{connection_id}
Authorization: Bearer linx_ingest_...
Content-Type: application/json
```

O gateway encaminha `/api/v1/ingest/` ao `control_api`. O token é autenticado
por conexão e nunca aceita JWT de usuário. Respostas:

- `202` — `{"accepted": true, "event_id": "<uuid>"}`;
- `401` — token ausente, inválido ou conexão inativa;
- `404` — conexão inexistente, `provider_type` divergente da conexão ou device
  fora da aplicação/conexão;
- `422` — payload malformado para o provedor;
- `503` — publicador canônico indisponível.

Exemplo `curl` para cliente Infra/headless com `generic_ingest`:

```bash
export LINX_INGEST_URL="https://api.seudominio.com/api/v1/ingest/v1/generic_ingest/00000000-0000-0000-0000-000000000000"
export LINX_INGEST_TOKEN="linx_ingest_..."

curl -sS -X POST "$LINX_INGEST_URL" \
  -H "Authorization: Bearer $LINX_INGEST_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "dev_eui": "0011223344556677",
    "timestamp": "2026-01-10T12:30:00Z",
    "payload_raw": "AQIDBA==",
    "decoded": {"temperature": 23.5, "humidity": 61},
    "radio": {"rssi": -87, "snr": 9.5, "gateway_id": "gw-001"}
  }'
```

Resposta esperada (`202`):

```json
{"accepted": true, "event_id": "66666666-6666-6666-6666-666666666666"}
```

Para `ttn`/`everynet`/`chirpstack`, envie o payload bruto no formato do
provedor; o `control_api` o normaliza para o mesmo evento canônico. Após a
ingestão, os dados seguem o pipeline normal da aplicação: persistência no
TimescaleDB local, consulta histórica (§3), stream SSE (§4) e webhooks (§5).
Para o contrato externo de conexões (ainda não exposto no edge), veja
[Modos de operação](../arquitetura/modos-operacao.md).

## 11. Onboarding self-service (SaaS e Infra/headless)

O onboarding cria o tenant (quando `tenant` é enviado), a aplicação, o job de
provisionamento e as credenciais de API (com escopos da allowlist) em um único
fluxo, sem depender do console. Também registra a modalidade (`saas` | `infra`)
e o plano (`free` | `standard` | `pro`), aplica o catálogo único de
limites/quotas e pode criar opcionalmente uma conexão southbound com token de
ingestão.

- **Rota:** `POST /api/v1/onboarding/infra` (no `control_api`, atrás do
  gateway/console; não faz parte do OpenAPI externo `/ext/v1`).
- **Payload:** envia `tenant` (`{name, description}`) para criar um tenant novo
  no ChirpStack e no banco, **ou** `tenant_id` para reutilizar um tenant
  existente. Os dois campos são mutuamente exclusivos e um deles é obrigatório.
  Também aceita `modality`, `plan`, `application`, credencial (`credential` ou
  `credentials`) e `network_connection` opcional.
- **Autenticação:** JWT de owner/admin do tenant **ou** `X-Service-Token` ops.
  Ao criar tenant novo, o JWT autenticado vira owner/admin (quando o usuário
  existe); com `tenant_id`, exige permissão owner/admin nesse tenant. Não há
  chave bootstrap pública; chaves de API externa (`linx_live_...`) não criam
  recursos de onboarding.
- **Idempotência obrigatória:** header `Idempotency-Key`, escopado por
  `(scope, endpoint, chave)`, onde `scope` é o `tenant_id` (tenant existente)
  ou o principal autenticado (criação de tenant). Replay com o mesmo corpo
  devolve o mesmo resultado **sem** `api_key`/`ingest_token`; corpo divergente
  com a mesma chave responde `409`. Ausência do header responde `400`.
- **Atomicidade:** falha parcial em ChirpStack (tenant/aplicação),
  RabbitMQ (incluindo `put_user`/`set_permissions` parciais) ou Mosquitto é
  compensada; nenhum registro de idempotência é gravado em falha. Erros de
  ChirpStack/RabbitMQ/MQTT respondem `502` (nunca `500`).
- **Segredos:** `api_key` (`linx_live_...`) e `ingest_token` (`linx_ingest_...`)
  aparecem **somente na primeira resposta** (`Cache-Control` recomendado no
  cliente/cofre). Auditoria e replay nunca devolvem nem registram esses valores.
- **Features por modalidade:** em `infra`, dashboard/regras/alertas/contatos
  SaaS respondem `403 {"code":"feature_disabled","feature":"rules","modality":"infra"}`;
  isso cobre `POST /rules`, `GET /rules` (com ou sem `application_id`),
  `PATCH`/`DELETE /rules/{id}` e o histórico do dashboard
  (`GET /api/v1/telemetry`, feature `dashboard`). API externa, webhooks, SSE e
  ingestão continuam habilitados. O frontend traduz esse corpo para uma
  mensagem legível. Limites por plano estão em
  [Modos de operação](../arquitetura/modos-operacao.md#modalidade-plano-limites-e-features-catálogo-unico).

### 11.1 Criar um app Infra/headless via `curl` (ops)

```bash
export LINX_CONTROL_API="https://api.seudominio.com"
export OPS_SERVICE_TOKEN="<X-Service-Token ops>"   # ou use JWT do owner
export ONBOARDING_KEY="$(uuidgen)"

curl -sS -X POST "$LINX_CONTROL_API/api/v1/onboarding/infra" \
  -H "X-Service-Token: $OPS_SERVICE_TOKEN" \
  -H "Idempotency-Key: $ONBOARDING_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "tenant": {"name": "Fazenda Norte", "description": "Cliente headless"},
    "modality": "infra",
    "plan": "standard",
    "application": {"name": "Fazenda Norte", "description": "Sensores de solo"},
    "credential": {
      "name": "Integração headless",
      "scopes": ["apps:read", "telemetry:read", "webhooks:write"]
    },
    "network_connection": {
      "name": "Ingestão própria",
      "provider_type": "generic_ingest",
      "config": {},
      "is_default": true
    }
  }'
```

Resposta `201` (segredos só aqui; guarde-os em cofre):

```json
{
  "tenant_id": "00000000-0000-0000-0000-000000000000",
  "tenant": {
    "id": "00000000-0000-0000-0000-000000000000",
    "name": "Fazenda Norte",
    "modality": "infra",
    "plan": "standard"
  },
  "modality": "infra",
  "plan": "standard",
  "application": {"id": "11111111-1111-4111-8111-111111111111", "name": "Fazenda Norte"},
  "job_id": "22222222-2222-4222-8222-222222222222",
  "job_status": "pending",
  "credential": {
    "id": "33333333-3333-4333-8333-333333333333",
    "name": "Integração headless",
    "key_prefix": "linx_live_AbCdEfGh",
    "scopes": ["apps:read", "telemetry:read", "webhooks:write"],
    "api_key": "linx_live_..."
  },
  "credentials": [{"id": "33333333-3333-4333-8333-333333333333", "api_key": "linx_live_..."}],
  "network_connection": {
    "id": "44444444-4444-4444-8444-444444444444",
    "provider_type": "generic_ingest",
    "ingest_token": "linx_ingest_..."
  },
  "endpoints": {
    "api_base_url": "/api/v1/ext/v1",
    "app_url": "/api/v1/ext/v1/apps/11111111-1111-4111-8111-111111111111",
    "telemetry_url": "/api/v1/ext/v1/apps/11111111-1111-4111-8111-111111111111/telemetry",
    "stream_url": "/api/v1/ext/v1/apps/11111111-1111-4111-8111-111111111111/stream",
    "webhooks_url": "/api/v1/ext/v1/apps/11111111-1111-4111-8111-111111111111/webhooks",
    "ingest_url": "/api/v1/ingest/v1/generic_ingest/44444444-4444-4444-8444-444444444444"
  }
}
```

Repetir a chamada com a mesma `Idempotency-Key` e o mesmo corpo devolve o mesmo
`tenant_id`/`application.id`/`job_id` sem `api_key`/`ingest_token`; mudar o
corpo com a mesma chave responde `409`. Para reutilizar um tenant já existente
(por exemplo criado pelo signup do console), envie `"tenant_id": "<uuid>"` no
lugar de `"tenant"`. Para consumir no cliente Infra, use a API key
criada nos endpoints `apps`, `devices`, `telemetry` e `stream` (§2–§4),
configure webhooks com escopo `webhooks:write` (§5) e, se houver conexão
southbound, envie uplinks com o `ingest_token` para `ingest_url` (§10.3).

> **Limitação de contrato:** `network_connections` continua disponível por
> JWT/console e opcionalmente no onboarding (acima), mas as rotas externas
> `/api/v1/ext/v1/apps/{app_id}/network-connections` ainda **não** são
> roteadas pelo `integration_edge` nem publicadas no OpenAPI público. Expor
> essas rotas no edge é follow-up separado.

## 12. Leitura de telemetria pelo ThingsBoard

O ThingsBoard consome a telemetria por um endpoint de leitura dedicado de cada
tenant: `GET https://<FRONTEND_DOMAIN>/ext/telemetry`, autenticado com
`Authorization: Bearer <token>` gerado na UI em **Integrações → Integração
ThingsBoard** (rota JWT `board-integrations`). O token é exibido uma única vez
e pode ser rotacionado/revogado; a leitura fica isolada por aplicação no
`telemetry_edge` local do tenant, que lê o TimescaleDB do próprio tenant.

Não há mais envio outbound (`POST` na Device HTTP API), `device_tokens` nem
histórico de entregas para o ThingsBoard. Detalhes, contrato, parâmetros e
troubleshooting: [Integração com o ThingsBoard](../integracoes/thingsboard.md).
