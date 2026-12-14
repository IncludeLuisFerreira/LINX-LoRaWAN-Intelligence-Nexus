# Integração de saída para IoT Boards — MVP ThingsBoard (#TBD)

## 1. Intenção e por quê

O fluxo oficial passa a ser:

```
Sensor → Gateway → LINX (coleta, guarda e envia) → ThingsBoard / outros boards
```

O LINX é a **origem** e a **fonte da verdade**: já coleta via ChirpStack/MQTT,
persiste no TimescaleDB, expõe histórico REST, SSE e webhooks assinados. O que
falta é uma saída de primeira classe para *IoT boards* — um pipeline que pegue a
telemetria já normalizada e a publique num board externo, começando pelo
ThingsBoard, sem transformar o board em dependência do armazenamento ou da API.

Objetivo imediato: **algo demonstrável amanhã** (dado real do LINX virando
gráfico no ThingsBoard) com uma fatia mínima que já nasça extensível a outros
boards.

## 2. Objetivos

1. Contrato canônico interno de telemetria de saída, independente de board.
2. Interface de adaptador (`BoardAdapter`) + implementação `ThingsBoardAdapter`.
3. Configuração/credenciais por aplicação, com CRUD autenticado no `control_api`.
4. Entrega assíncrona desacoplada do ingest, com retry, idempotência e
   observabilidade (status por entrega).
5. Rodar localmente de ponta a ponta para a demo (incluindo o `telemetry_edge`,
   hoje parado por falta do `timescaledb-central`).
6. Plugar um segundo board no futuro **sem migração de schema nem mudança no
   ingest**.

## 3. Não-objetivos (MVP)

- UI no frontend para configurar boards (só API/curl).
- Downlinks/comandos do board para o device; o fluxo é só saída.
- Auto-provisionamento de devices no ThingsBoard (device é pré-criado e
  associado ao gateway no board).
- Generalizar `webhook_endpoints`/`webhook_deliveries` em uma abstração única.
- Alterações no `identity_api` além da migration necessária (mesmo Postgres).
- Alterações em `client/frontend/...` (há trabalho de outro agente no working
  tree).

## 4. Anti-objetivos

- TTN (ou qualquer provedor) como origem do fluxo. Origem é o gateway→LINX.
- Sincronizar/espelhar dados de volta do board para o LINX.
- Bloquear o ingest ou o SSE quando o board está fora: falha de board é
  isolada, com retry e log, como no worker de webhooks.
- Acoplar o contrato de saída ao payload cru do provedor (ChirpStack/TTN).

## 5. Restrições

- Multi-tenant: toda integração pertence a uma `application`; nenhum evento
  pode cruzar `app_id`.
- Segredos (token do board) nunca em log nem em resposta de listagem.
- `telemetry_edge` não roda no ambiente dev atual; `timescaledb-central` não
  existe em nenhum compose (`scripts/dev-stack.sh:25,669`).
- Não commitar arquivos de outras tasks presentes no working tree
  (`client/frontend/...`, `identity_api/routes/me.py` etc.).

## 6. Caminhos considerados

| Caminho | Prós | Contras | Decisão |
|---|---|---|---|
| **A. Relay externo** (webhook → tradutor → TB) | Zero mudança no LINX; demo imediata | Transformação/segredo fora do LINX; webhook exige assinatura que o TB não valida | Só como ponte descartável de demo |
| **B. Worker de saída no `telemetry_edge` + `BoardAdapter`** | Reusa fan-out/Redis/retry/DB; arquitetura multi-board; dentro da fronteira de confiança | Migration + CRUD + worker + adapter | **Escolhido** |
| **C. Estender `webhook_endpoints` com `kind/config`** | Menos código | Mistura semântica de webhook genérico com board IoT; contrato de webhook fica ambíguo | Descartado |

## 7. Desenho

### 7.1 Contrato canônico de saída

Novo módulo `telemetry_edge/boards/contract.py`:

```python
@dataclass(frozen=True)
class OutboundTelemetry:
    app_id: str
    device_name: str          # dev_eui por padrão
    event_type: str
    timestamp_ms: int
    values: dict[str, float | int]
    rssi: int | None = None
    snr: float | None = None
    envelope_id: str | None = None
```

Regras de transformação (`build_outbound(item: TelemetryItem)`):

- `values` recebe **apenas** entradas numéricas de `item.payload`
  (`int`/`float`, excluindo `bool`). Strings como `payload_raw`, `provider`,
  `network_connection_id` são descartadas — não são medidas.
- `rssi`/`snr` viram chaves de telemetria `rssi`/`snr` quando não nulos.
- `timestamp_ms` = `int(item.timestamp.timestamp() * 1000)`.
- `device_name` = `dev_eui` (override opcional por `device_map` na config).
- Se `values` ficar vazio após o filtro, o evento é descartado com log
  (`board.event_skipped`), sem criar entrega.

### 7.2 Interface de adaptador

`telemetry_edge/boards/base.py`:

```python
class BoardAdapter(Protocol):
    kind: str
    async def send(
        self,
        integration: BoardIntegrationRuntime,  # config + credenciais decifradas
        items: list[OutboundTelemetry],
    ) -> BoardSendResult: ...
```

`boards/registry.py` mapeia `kind` → instância. Segundo board = novo módulo +
entrada no registry; nenhuma mudança no schema, no fan-out ou no worker.

### 7.3 `ThingsBoardAdapter` (MVP)

`telemetry_edge/boards/thingsboard.py`, modo **`device_token`**.

Validação feita na documentação oficial do ThingsBoard: a *Gateway API* é
**MQTT-only** (`v1/gateway/telemetry`); não há endpoint HTTP de gateway. O
transporte HTTP disponível é a *Device HTTP API*, autenticada pelo access token
**do device**:

```
POST {base_url}/api/v1/{device_access_token}/telemetry
Content-Type: application/json

[
  {"ts": 1765635751123, "values": {"temperature": 21.5, "humidity": 60, "rssi": -98}}
]
```

- Cada `dev_eui` precisa de um token no mapa de credenciais da integração.
  Device sem token é descartado com log `board.device_unmapped` (sem entrega).
- Batch por device (até `board_batch_size`, default 100 eventos); um `POST` por
  device/token por ciclo. **Unidade de retry = o lote de um device numa
  integração**: falha transitória marca `failed` todas as linhas do lote e
  agenda uma entrada de retry com os eventos do lote; falha permanente
  (`401/403/404`) marca todas as linhas do lote como `dead`.
- `2xx` = sucesso. `401/403/404` = falha permanente (marca `dead`; token ou
  device inválido não melhora com retry). `429/5xx/rede` = retry com o mesmo
  backoff do webhook (`BACKOFF_SCHEDULE`, 8 tentativas, importado de
  `webhook_delivery`).
- Pré-requisito documentado para a demo: no TB, criar um device com nome igual
  ao `dev_eui` do sensor e colar o access token na integração.
- Gateway MQTT (um token para vários devices) fica como **follow-up**; a config
  já reserva `mode` para isso. Isso evita adicionar cliente MQTT ao
  `telemetry_edge` no MVP.

### 7.4 Persistência (Postgres principal)

Novos models em `linx_core/shared/src/linx_shared/models/` e migration em
`linx_core/services/identity_api/migrations/versions/` (mesmo banco das tabelas
de webhook; é a única alteração em `identity_api` e é estritamente necessária).

`board_integrations`:

| Coluna | Tipo |
|---|---|
| `id` | UUID PK |
| `application_id` | UUID FK `application` CASCADE, index |
| `kind` | `String(32)` (`thingsboard`), **sem CHECK**: validado no schema da API e no registry de adapters para permitir novo board sem migration |
| `enabled` | bool |
| `config` | JSONB (não-secreto: `base_url`, `mode`, `device_map`, `send_radio`) |
| `credentials_encrypted` | `LargeBinary` (AES-GCM via `linx_shared.security.encrypt_secret`, chave `LINX_ENCRYPTION_KEY`; JSON `{"device_tokens": {"<dev_eui>": "<token>"}}`, futuro `gateway_token`) |
| `created_at` / `updated_at` | timestamptz |
| UNIQUE | `(application_id, kind)` |

`board_deliveries` (espelha `webhook_deliveries`):

| Coluna | Tipo |
|---|---|
| `id` | BigInteger PK |
| `integration_id` | UUID FK `board_integrations` CASCADE |
| `application_id` | UUID FK `application` CASCADE |
| `event_id` | UUID (do `envelope_id`/uuid5 do evento) |
| `event_type` | String(32) |
| `status` | String(16): `pending`/`success`/`failed`/`dead` |
| `attempts` | SmallInteger |
| `last_status_code` | Integer null |
| `last_error` | Text null |
| `next_attempt_at` / `created_at` / `completed_at` | timestamptz |
| UNIQUE | `(integration_id, event_id)` (idempotência) |

### 7.5 Pipeline e isolamento

`Fanout.publish` (`telemetry_edge/fanout.py`) passa a fazer também
`RPUSH linx.telemetry.boards.{app_id}` — mesma estratégia já usada para
`linx.telemetry.webhooks.{app_id}`, sem consultar o banco no caminho do ingest.

Novo `BoardWorker` (`telemetry_edge/board_dispatch.py`), rodando no lifespan ao
lado do `WebhookWorker`:

1. `SCAN linx.telemetry.boards.*`, `LPOP` em lote.
2. Resolve integrações habilitadas da app (cache em memória com TTL
   `board_cache_ttl_seconds`, default 30s). Sem integração → descarta e segue.
3. Filtra por `events` (default `["up"]`), transforma via
   `build_outbound`, agrupa por integração e chama o adapter.
4. Registra `board_deliveries`; falha transitória agenda retry
   (`RedisBoardRetryQueue`, zset `linx.telemetry.board.retries`, mesmo padrão
   de `webhook_retry.py`); falha de uma integração nunca quebra as demais.
5. Logs estruturados: `board.dispatch`, `board.delivery_ok`,
   `board.delivery_failed`, `board.dead`.

Fila sem drenagem cresce (como a de webhooks) — monitorar `LLEN`; worker
sempre drena, então fica limitada na prática.

### 7.6 Configuração e autenticação (CRUD)

`control_api`, somente superfície **JWT** no MVP (a rota interna do edge
fica para quando o API externo expuser boards; não criar código sem consumidor):

- `routes/board_integrations.py`
  (`/api/v1/tenant/{tenant_id}/applications/{app_id}/board-integrations`,
  `require_access_token` + `ensure_tenant_access`).
- Endpoints: `POST` (201), `GET` lista, `PATCH`, `DELETE`,
  `GET /{id}/deliveries`. Respostas **nunca** devolvem tokens; expõem
  `has_credentials: bool` e a lista de `dev_eui` mapeados (sem os valores).
- `kind` aceito pelo schema: `Literal["thingsboard"]`; novo board amplia o
  Literal e o registry, sem migration.
- Inclusão em `control_api/main.py` (mesmo padrão de `webhooks_jwt_router`).

### 7.7 Settings novos (`telemetry_edge/config.py`)

`board_queue_prefix` (`linx.telemetry.boards`), `board_worker_poll_seconds`,
`board_worker_batch_size`, `board_retry_poll_seconds`,
`board_retry_batch_size`, `board_http_timeout_seconds`,
`board_cache_ttl_seconds`. Mesmos defaults dos equivalentes de webhook.

## 8. Ambiente local (desbloqueia a demo)

Hoje `telemetry_edge` está `Exited` porque `TELEMETRY_STORE_URL` aponta para
`timescaledb-central`, que não existe em compose algum. Correção mínima:

1. `infra/docker-compose.base.yml`: adicionar
   `timescaledb-central` (`timescale/timescaledb:2.13.1-pg14`, banco
   `telemetry`, user/senha do `.env`, volume próprio, rede `linx-network`,
   healthcheck `pg_isready`). O `TelemetryStore.init_schema` já cria schema,
   tabela, índices e hypertable (com fallback para tabela comum se a extensão
   não existir) — não há migration manual do store.
2. `scripts/dev-stack.sh`: subir `timescaledb-central` junto do `rabbitmq` da
   base e **incluir `telemetry_edge`** no `up` do core (hoje removido em
   `:669`); `integration_edge` continua fora (não é necessário para boards).
   A demo usa o fluxo completo `dev-up` (Mosquitto → `routing` → RabbitMQ →
   `telemetry_edge`), não só o base.
3. Subir: `make dev-up` (ou os compose correspondentes) e conferir
   `docker ps` com `timescaledb-central` e `telemetry_edge` saudáveis.
4. Sanidade: `curl -s localhost:8013/healthz` e `docker logs` sem erro de
   conexão; RabbitMQ já declara `linx.telemetry.central` pelo `routing`
   (`RABBIT_CENTRAL_QUEUE`, `middleware/services/routing/src/routing/publisher.py`).

## 9. Demo amanhã — roteiro de validação

**Caminho B (preferido):**

1. `make dev-up` (stack completa, agora com `timescaledb-central` e
   `telemetry_edge`). Criar tenant/aplicação/device pela UI e anotar
   `tenant_id` e `app_id`; `make dev-bind-app APP_ID=<id>`.
2. ThingsBoard local (`docker run -d -p 9090:9090 thingsboard/tb-postgres`) ou
   instância cloud informada.
3. No TB: criar um device com nome = `dev_eui` do sensor e copiar o access
   token (Device HTTP API).
4. Obter JWT: `POST /api/v1/auth/login` (admin local `admin@linx.dev` /
   `admin12345`, ver `make dev-smoke`) e usar como `Authorization: Bearer`.
5. Criar integração via API:
   `POST /api/v1/tenant/{tenant_id}/applications/{app_id}/board-integrations`
   com
   `{"kind":"thingsboard","config":{"base_url":"http://...","mode":"device_token"},"credentials":{"device_tokens":{"<dev_eui>":"<token>"}}}`.
6. Emitir telemetria real: `scripts/dev-stack.sh simulate` (ou sensor físico).
7. Conferir `GET .../board-integrations/{id}/deliveries` → `success` e o valor
   mais recente no TB (aba Latest telemetry / widget).

**Ponte A (fallback descartável, não commitada):** se o `telemetry_edge` não
subir a tempo, um script em `/tmp` consome uma **fila própria** ligada aos
exchanges `linx.telemetry.*` com `#` (não competindo com a fila central),
transforma o envelope com as mesmas regras de 7.1 e faz `POST` na Device HTTP
API do TB com o token do device (`/api/v1/{token}/telemetry`). Requisito: parar
a ponte assim que o worker B estiver ativo, para não duplicar entregas.

## 10. Arquivos em ordem de implementação

1. `linx_core/shared/src/linx_shared/models/board_integration.py` e
   `board_delivery.py`; imports em `linx_shared/db/base.py` e `models/__init__.py`.
2. `linx_core/services/identity_api/migrations/versions/<rev>_add_board_tables.py`
   (+ teste de schema em `linx_core/shared/tests/`).
3. `linx_core/services/control_api/src/control_api/routes/board_integrations.py`;
   registrar em `main.py`.
4. `telemetry_edge/boards/{__init__,contract,base,thingsboard,registry}.py`.
5. `telemetry_edge/board_repository.py`, `board_delivery.py`, `board_retry.py`,
   `board_dispatch.py`.
6. `telemetry_edge/fanout.py` (enqueue), `config.py` (settings), `main.py`
   (tasks do worker/retry no lifespan).
7. `infra/docker-compose.base.yml` + `scripts/dev-stack.sh` (ambiente).
8. Testes: transform (numéricos/strings/bool/ts), adapter (payload,
   401→dead, 5xx→retry), dispatcher (isolamento por app, filtro de evento,
   cache), rotas (token nunca retornado, isolamento de tenant/app).

## 10.1 Fora de escopo do MVP

- Kubernetes: `infra/kubernetes/base/telemetry-edge.yaml` com 2 réplicas e
  segredo `LINX_ENCRYPTION_KEY` não está no escopo desta entrega; rollout de
  produção é task separada.
- API externa (`integration_edge`) para boards e escopos `boards:*`.
- Gateway MQTT do ThingsBoard e auto-provisionamento de devices.

## 11. Segurança

- Token do board criptografado em repouso com `LINX_ENCRYPTION_KEY`
  (`encrypt_secret`/`decrypt_secret`), nunca em log nem na API.
- `base_url` configurável por tenant admin — risco de SSRF aceito no MVP com
  log/auditoria; validação de esquema `http(s)` e bloqueio de loopback/privado
  fica como endurecimento pós-demo.
- Entrega só por HTTPS em produção; TLS obrigatório no board.
- Nenhum evento cruza `app_id`; mesmo padrão de defesa em profundidade do
  worker de webhooks (revalida `integration.application_id`).

## 12. Riscos conhecidos

- Gateway API do ThingsBoard é MQTT-only; o MVP usa a Device HTTP API e exige
  um token por device. Mapa de tokens precisa ser mantido por device até existir
  provisionamento automático (follow-up).
- Device precisa existir no TB com o nome do `dev_eui`; token ausente/errado
  gera `dead` visível em `board_deliveries`. O TB pode responder `2xx` mesmo
  sem o device existir; por isso a demo confere Latest telemetry no board,
  não só o status da entrega.
- Timestamps em ms e dedup por `(integration_id, event_id)` evitam duplicação
  em retry; reenvio do mesmo instante no TB sobrescreve o ponto (idempotente).
- Fila Redis cresce se o worker ficar parado; monitorar `LLEN`.
- Coerção de tipos do TB: strings numéricas podem ser armazenadas como número;
  o contrato já envia só números, então o comportamento é previsível.

## 13. Decisões deixadas ao implementador

- Layout exato do batch (um `POST` por device/token vs. agrupado por
  integração) e se o adapter envia `rssi`/`snr` por default (`send_radio` true
  no MVP).
- Formato do escopo novo (`boards:read`/`boards:write`) e se reutiliza
  `webhooks:*` para reduzir atrito.
- Estratégia de cache (TTL fixo vs. invalidação no CRUD).
- Se o retry do board reaproveita `RedisRetryQueue` generalizado ou um zset
  dedicado (recomendado dedicado no MVP, sem tocar no webhook).
- Transporte gateway MQTT (follow-up) vs. manter só Device HTTP API por mais
  tempo; se gateway entrar, decidir cliente MQTT (`paho` já usado no `routing`)
  e ciclo de conexão no adapter.
