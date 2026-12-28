# Comunicação entre Serviços

> **Escopo deste documento:** como os serviços da plataforma se comunicam entre si —
> protocolos, contrato gRPC `AgentBridge`, fluxos de dados e configuração de rede. O
> contrato completo e os RPCs ainda não implementados estão descritos ao longo do
> documento.

---

## 1. Visão geral

A plataforma é um **sistema distribuído de serviços que conversam entre si**. A
orquestração é feita por stacks Compose por domínio (`infra`,
`infra/docker-compose.base.yml`, `linx_core` e `client`), conectados à rede
externa `linx-network`, o que permite alcançar cada serviço pelo **nome do
serviço** (resolução DNS interna do Compose).

Quatro protocolos sustentam a comunicação:

| Protocolo     | Uso                                                                               |
| :------------ | :-------------------------------------------------------------------------------- |
| **gRPC**      | Contratos binários `AgentBridge` (config do tenant) e `DockerProvisioner` (provisionamento Docker). |
| **HTTP/REST** | API do plano de controle (gateway → `identity_api`/`control_api`) e leitura de telemetria (`GET /telemetry`). |
| **MQTT**      | Ingestão de uplinks LoRaWAN publicados pelo ChirpStack (ChirpStack → `routing`).  |
| **AMQP**      | Ingestão de telemetria normalizada: exchange `topic` `linx.telemetry` do RabbitMQ → `telemetry_consumer`. |
| **WebSocket** | Leitura em tempo real de telemetria (`WS /ws/telemetry/{app_id}`).                |

### 1.1 Serviços

| Serviço (Compose) | Tecnologia            | Porta           | Papel                                                                              |
| :---------------- | :-------------------- | :-------------- | :--------------------------------------------------------------------------------- |
| `gateway`         | nginx                 | `8000` (host)   | Borda HTTP: `/api/v1/auth` e `/api/v1/tenant/{id}/invite` → `identity_api`; `/api/v1/rules`, `/api/v1/device-profile`, `/api/v1/devices`, `/api/v1/tenant` (CRUD/members), `/api/v1/tenant/{id}/applications` e `/api/v1/tenant/{id}/jobs` → `control_api`; resto → `identity_api`. |
| `identity_api`    | FastAPI (REST)        | `8000` (interna) | Identidade: auth/JWT, users e convite. Acessível pelo gateway. |
| `control_api`    | FastAPI (REST)        | `8000` (interna) | Plano de controle: rules, tenants/members, device profiles, devices, applications/status, jobs e replicação gRPC `SyncRule`. |
| `control_api` (gRPC) | gRPC (`grpcio`)     | `50051` (interna) | **Servidor** do contrato `AgentBridge` — responde `ReportViolation` (#336). `GetAppConfig` deprecado em 2026-12-04. |
| `docker_provisioner` | gRPC (`grpcio`)    | `50052` (interna) | **Servidor** do contrato `DockerProvisioner` — cria/reaproveita containers por aplicação. Único com acesso ao socket Docker. |
| `routing`         | Python (paho-mqtt + pika) | —        | Ingestão: consome uplinks MQTT, valida e publica envelopes no RabbitMQ.            |
| `rabbitmq`        | RabbitMQ 3 (AMQP)     | `5672`/`15672`  | Exchange `topic` durável por tenant `linx.telemetry.{app_id}`; usuário e permissões isoladas por aplicação. |
| `telemetry_consumer` | FastAPI            | `8000` (interna, não publicada) | Ambiente isolado por aplicação: consome a fila `linx.telemetry.{app_id}` com credencial do tenant, persiste no TimescaleDB e serve `GET /telemetry`/WebSocket. Acessível apenas pela rede do Compose. |
| `db`              | PostgreSQL 15         | `5432` (interna) | Banco do plano de controle (tenants/applications).                                 |
| `timescaledb`     | TimescaleDB (pg14)    | `5432` (interna) | Série temporal isolada do tenant (hypertable `telemetry`).                          |

> O `gateway` é o único serviço do plano de controle com mapeamento no host
> (`ports: "8000:8000"`). `identity_api`, `control_api` e
> `telemetry_consumer` escutam em `8000` **apenas dentro das redes do Compose**
> (sem `ports:`). Portanto, de fora do host, `localhost:8000` é o gateway; a
> URL externa `/api/v1/...` não muda.

### 1.2 Topologia

```mermaid
flowchart LR
    subgraph SaaS["Linx Core (plano de controle)"]
        ID["identity_api<br/>REST :8000"]
        AB["control_api<br/>gRPC :50051"]
        DP["docker_provisioner<br/>gRPC :50052"]
        DB[("db<br/>PostgreSQL 15")]
        ID --> DB
        AB --> DB
        ID -- "gRPC ProvisionApplication" --> DP
        DP -- "Docker API" --> DK[["Docker daemon"]]
    end

    MQTT[["Broker MQTT<br/>:8883 (TLS)"]]
    RT["routing<br/>(ingest)"]
    RMQ{{"RabbitMQ<br/>exchange linx.telemetry.{app_id}"}}
    TC["telemetry_consumer<br/>:8000"]
    TS[("timescaledb")]

    MQTT -- "uplink" --> RT
    RT -- "publish (topic)" --> RMQ
    RMQ -- "entrega (fila do tenant)" --> TC
    AG["tenant agent"] -- "gRPC ReportViolation" --> AB
    TC --> TS
    TC -. "GET /telemetry, WS" .-> FE["frontend"]
```

---

## 2. Mapa de comunicação

Resumo de **quem fala com quem**, por qual protocolo e em que momento:

| Origem                          | Destino                          | Protocolo             | Porta   | Propósito                                              | Momento       |
| :------------------------------ | :------------------------------- | :-------------------- | :------ | :----------------------------------------------------- | :------------ |
| `tenant (agent)`                 | `control_api`                    | gRPC                  | `50051` (interna) | `ReportViolation` (#95/#98; exige `AGENT_REPORT_TOKEN`) | por violação |
| `jobs_worker`                   | `docker_provisioner`             | gRPC                  | `50052` | `ProvisionApplication` (cria/reaproveita container)    | job de provisionamento |
| `identity_api`                  | `control_api`                    | HTTP/REST             | `8000` (interna) | `POST /api/v1/tenant/provision` (`X-Service-Token`) | signup Cognito |
| `docker_provisioner`            | Docker daemon                    | Docker API            | socket  | Criar/remover rede e container; publicar porta         | sob demanda   |
| Broker MQTT                     | `routing`                        | MQTT/TLS              | `8883`  | Receber uplinks LoRaWAN do ChirpStack                  | contínuo      |
| `routing`                       | `rabbitmq` (exchange `linx.telemetry.{app_id}`) | AMQP            | `5672`  | Publicar envelope normalizado (routing key por tópico) | por uplink    |
| `rabbitmq` (fila do tenant)     | `telemetry_consumer`             | AMQP                  | `5672`  | Entregar envelope na fila `linx.telemetry.{app_id}` (credencial do tenant) | por evento    |
| `telemetry_consumer`            | `timescaledb`                    | PostgreSQL (`asyncpg`)| `5432`  | `INSERT` idempotente e `SELECT` na hypertable `telemetry` | por evento / leitura |
| `telemetry_edge` (por tenant)   | `timescaledb` + Redis do tenant  | PostgreSQL + Redis    | `5432`/`6379` | Histórico, SSE, webhooks e `GET /ext/telemetry` lendo o banco local | contínuo |
| ThingsBoard                     | `telemetry_edge` (tenant)        | HTTP/REST (GET)       | `443` (borda TLS) | `GET https://<FRONTEND_DOMAIN>/ext/telemetry` com token dedicado `Bearer` | sob demanda |
| `control_api` / `identity_api` | `db`                             | PostgreSQL            | `5432`  | Ler/escrever o plano de controle                       | contínuo      |
| Clientes na rede do Compose     | `telemetry_consumer`             | HTTP/REST + WebSocket | `8000` (interna) | Histórico (`GET /telemetry`) e stream (`WS /ws/telemetry/{app_id}`) | sob demanda / contínuo |
| Frontend / clientes externos    | `gateway`                        | HTTP/REST             | `8000` (host) | `/api/v1/auth` e `/api/v1/tenant/{id}/invite` → `identity_api`; `/api/v1/rules`, `/api/v1/device-profile`, `/api/v1/devices`, `/api/v1/tenant` (CRUD/members), `/api/v1/tenant/{id}/applications` e `/api/v1/tenant/{id}/jobs` → `control_api`; resto → `identity_api` | sob demanda   |
| `control_api`                  | tenant (`telemetry_consumer`)    | gRPC                  | configurável | `SyncRule`/`DeleteRule` com Bearer `APP_SERVICE_TOKEN` derivado por aplicação | ao criar/alterar/excluir regra / retry |

> **Direção do gRPC:** o contrato é único (`AgentBridge`), mas cada lado hospeda o RPC
> que lhe cabe. O **plano de controle** hospeda `ReportViolation` (em `control_api`);
> `GetAppConfig`/`agent_bridge` foram deprecados em 2026-12-04 (#336).

> **Isolamento de rede:** cada aplicação provisionada recebe uma rede bridge
> exclusiva `linx-app-<app_id>`, com labels de gerenciamento. O
> `DeprovisionApplication` remove o container e depois a rede; a rede não é
> apagada se ainda tiver endpoints ou pertencer a outra aplicação. Assim, um
> container da aplicação A não tem rota direta para containers da aplicação B.

---

## 3. Contrato gRPC — `AgentBridge`

O contrato é versionado na raiz do repositório em [`proto/linx_agent.proto`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/main/proto/linx_agent.proto)
e é **compartilhado** entre o Linx Core e o agente do tenant. Os stubs Python
são gerados por `scripts/gen_proto.sh` no pacote compartilhado `linx_shared.grpc`;
`control_api` e `telemetry_consumer` consomem esse pacote via path dependency (#215).

- **Pacote:** `linx`
- **Proto:** `proto3`
- **Serviço:** `AgentBridge`

### 3.1 RPCs

| RPC               | Request          | Response    | Direção                    | Status                              |
| :---------------- | :--------------- | :---------- | :------------------------- | :---------------------------------- |
| `GetAppConfig`    | `AppId`          | `AppConfig` | Cliente → SaaS             | **Depreciado em 2026-12-04** (#336) |
| `IngestTelemetry` | `TelemetryEvent` | `Ack`       | SaaS → Cliente             | Não implementado                    |
| `SyncRule`        | `Rule`           | `Ack`       | SaaS → Cliente             | Emissor no `control_api` (#90); receptor no tenant (#98) |
| `ReportViolation` | `Violation`      | `Ack`       | Cliente → SaaS             | Implementado no `control_api` (#336); cliente no tenant (#95) |

### 3.2 Mensagens do fluxo de configuração

**`AppId`** — identifica a aplicação (tenant) cuja configuração se deseja.

| Campo    | Tipo   | # | Descrição                         |
| :------- | :----- | :- | :-------------------------------- |
| `app_id` | string | 1 | Identificador UUID da aplicação.  |

**`AppConfig`** — configuração devolvida pelo SaaS.

| Campo         | Tipo   | # | Descrição                                                        |
| :------------ | :----- | :- | :--------------------------------------------------------------- |
| `app_id`      | string | 1 | Identificador UUID da aplicação.                                 |
| `db_host`     | string | 2 | Host do TimescaleDB do tenant.                                   |
| `db_port`     | uint32 | 3 | Porta do TimescaleDB.                                            |
| `db_name`     | string | 4 | Nome do banco do tenant.                                         |
| `db_user`     | string | 5 | Usuário do banco.                                                |
| `db_password` | string | 6 | Senha do banco.                                                  |
| `mqtt_topic`  | string | 7 | Tópico MQTT de assinatura (`application/{app_id}/device/+/event/up`). |

**`Ack`** — confirmação genérica usada pelos demais RPCs do contrato.

| Campo   | Tipo   | # | Descrição                                   |
| :------ | :----- | :- | :------------------------------------------ |
| `ok`    | bool   | 1 | `true` se a operação foi aceita.            |
| `error` | string | 2 | Mensagem de erro (vazia em caso de sucesso). |

---

## 4. Fluxo gRPC: `ReportViolation` (`control_api`)

O contrato `AgentBridge` é único (`proto/linx_agent.proto`), mas cada lado hospeda
o RPC que lhe cabe. **`GetAppConfig`/`agent_bridge` estão deprecados desde
2026-12-04 (#336)**: o `telemetry_consumer` é o cliente gRPC do tenant e
nenhum RPC do plano de controle devolve credencial de banco (`db_password`).

O `control_api` hospeda `ReportViolation`; o cliente (tenant) é a issue #95 e a
injeção de rede/token é a #98.

### 4.1 Sequência

```mermaid
sequenceDiagram
    autonumber
    participant AG as tenant (agent, cliente gRPC)
    participant CA as control_api (servidor gRPC)
    participant DB as db (PostgreSQL)

    Note over AG: violação detectada
    AG->>CA: ReportViolation(Violation{rule_id, dev_eui, message, violation_id}) — Bearer AGENT_REPORT_TOKEN
    CA->>CA: valida token, UUIDs e dev_eui
    CA->>DB: SELECT alert WHERE id = violation_id (idempotência)
    CA->>DB: SELECT rule WHERE id = rule_id
    CA->>DB: INSERT alert (notified=false, triggered_at=now)
    CA-->>AG: Ack{ok=true}
```

### 4.2 Comportamento do servicer

1. Token ausente/errado → `UNAUTHENTICATED` (comparação em tempo constante, sem
   vazar o valor esperado).
2. `rule_id`/`violation_id` fora de UUID ou `dev_eui` vazio/> 16 →
   `Ack(ok=false)`.
3. `violation_id` já persistido → `Ack(ok=true)` sem duplicar (retry idempotente).
4. Regra inexistente → `Ack(ok=false, error="rule not found")`.
5. `message` vazio → fallback `<sensor_field> <operator> <threshold>` da regra.
6. Erro de banco → `UNAVAILABLE`, sem vazar SQL ou credencial.
7. `GetAppConfig`, `IngestTelemetry` e `SyncRule` respondem `UNIMPLEMENTED` no
   `control_api`.

### 4.3 Segurança

- `AGENT_REPORT_TOKEN` é obrigatório no startup quando `GRPC_ENABLED=true`
  (≥32 chars, sem placeholder, distinto dos demais tokens).
- `SyncRule`/`DeleteRule` usam o `APP_SERVICE_TOKEN` derivado de
  `APP_SERVICE_TOKEN_PEPPER` + `application_id`; o receptor valida contra o
  seu próprio token e o upsert nunca altera `app_id`.
- A troca do antigo token estático por aplicação exige deploy coordenado de
  `control_api` e `telemetry_consumer`; não há fallback para o token antigo.
- URLs de webhooks e `base_url` de provedores exigem HTTPS público; DNS é
  revalidado com IP pinado no envio e redirects não são seguidos (#439).
- A porta `50051` é `expose` no Compose — **nunca** `ports: "50051:50051"`.
- mTLS (`GRPC_CA_CERT_PATH`, `GRPC_CERT_CHAIN_PATH`,
  `GRPC_PRIVATE_KEY_PATH` configurados juntos; configuração parcial aborta o
  startup). Em produção os três são obrigatórios; em dev local o servidor sobe
  sem TLS e loga warning. Os certificados são gerados por
  `scripts/gen-grpc-certs.sh` (host default `control_api`, cliente
  `linx-tenant-agent`).
- **Pendência (#95/#98):** containers provisionados vivem em
  `linx-app-<app_id>` e não têm rota para o `control_api`; a conectividade e a
  injeção do `AGENT_REPORT_TOKEN` no tenant ficam para essas issues.

---

## 5. Fluxo de ingestão de telemetria

Fecha o caminho do dado: `Mosquitto → routing (ingest) → exchange topic "linx.telemetry.{app_id}" → telemetry_consumer → TimescaleDB/WebSocket`.

O serviço `middleware/services/routing` consome os uplinks LoRaWAN publicados pelo
ChirpStack no broker MQTT, valida a integridade da mensagem, normaliza um envelope e
publica no exchange `topic` durável **do tenant** (`linx.telemetry.{app_id}`),
derivado do `app_id` do uplink. O middleware **não** resolve tenant nem endpoint: a
distribuição para os consumidores finais é feita por filas e bindings no RabbitMQ.

O `routing` declara, sob demanda, o exchange de cada tenant e liga a fila durável de
auditoria (`RABBIT_AUDIT_QUEUE`, default `linx.telemetry.audit`) a **todos** os
exchanges de tenant com binding `#`, de modo que nenhuma mensagem é descartada e a
auditoria agrega a telemetria de toda a plataforma. A leitura dessa fila é restrita
ao usuário administrativo.

O consumidor final é o `telemetry_consumer`, um serviço por tenant que declara a fila
durável `linx.telemetry.{app_id}` com binding `application.{app_id}.#` no exchange do
tenant, persiste na hypertable `telemetry` de forma idempotente e retransmite os
eventos via WebSocket. Cada tenant usa um usuário RabbitMQ próprio
(`tenant.{app_id}`) com permissões `configure`/`write`/`read` restritas ao seu
namespace `^linx\.telemetry\.{app_id}(\.|$)`, provisionado pelo `control_api` na
criação da aplicação (ver `docs/telemetry-consumer/rabbitmq-isolation.md`).

### 5.1 Sequência

```mermaid
sequenceDiagram
    autonumber
    participant MQ as Mosquitto
    participant RT as routing (ingest)
    participant RMQ as RabbitMQ (exchange linx.telemetry.{app_id})
    participant CO as telemetry_consumer
    participant DB as TimescaleDB

    MQ-->>RT: application/{app_id}/device/{dev_eui}/{event_type}
    Note over RT: parse do tópico + valida JSON/object/time + cap de payload
    RT->>RT: build_envelope
    RT->>RMQ: publish exchange=linx.telemetry.{app_id} routing_key=application.{app_id}.device.{dev_eui}.{event_type}
    Note over RT: publisher confirm
    RT-->>MQ: ack MQTT (manual_ack) só após o confirm
    RMQ-->>CO: entrega na fila linx.telemetry.{app_id} (credencial do tenant)
    CO->>DB: INSERT ... ON CONFLICT (dev_eui, time, event_type) DO NOTHING
    CO-->>RMQ: ack (sucesso ou duplicata; DLQ + ack em falha definitiva)
    CO-->>CO: broadcast WebSocket do evento persistido
```

### 5.2 Routing key

Formato `application.{app_id}.device.{dev_eui}.{event_type}`, derivado dos segmentos
do tópico MQTT consumido.

| Segmento     | Origem                                              |
| :----------- | :-------------------------------------------------- |
| `app_id`     | 2º segmento do tópico (`application/{app_id}/...`). |
| `dev_eui`    | 4º segmento (`.../device/{dev_eui}/...`).           |
| `event_type` | 6º segmento (`.../event/{event_type}`).             |

Cada segmento é validado por uma regex restritiva (`^[A-Za-z0-9_-]+$`) para que um
`app_id`/`dev_eui` com `.` não altere a estrutura da routing key nem falsifique
bindings. Quando o corpo traz `deviceInfo.devEui`/`deviceInfo.applicationId`, eles
precisam bater com o tópico; divergência descarta a mensagem.

### 5.3 Envelope normalizado

| Campo        | Tipo          | Obrigatório | Descrição                                                    |
| :----------- | :------------ | :---------- | :----------------------------------------------------------- |
| `app_id`     | string        | sim         | Aplicação de origem, extraída do tópico.                     |
| `dev_eui`    | string        | sim         | Identificador do dispositivo LoRaWAN.                        |
| `event_type` | string        | sim         | Tipo do evento (`up`, etc.), extraído do tópico.             |
| `payload`    | objeto (JSON) | sim         | Campo `object` do uplink ChirpStack (payload decodificado).  |
| `rssi`       | inteiro       | não         | Presente quando `rxInfo[0].rssi` existe no uplink.           |
| `snr`        | número        | não         | Presente quando `rxInfo[0].snr` existe no uplink.            |
| `timestamp`  | string        | sim         | Campo `time` do uplink ChirpStack.                           |

A mensagem é publicada com `content_type: application/json` e `delivery_mode: 2`
(persistente).

### 5.4 Tratamento de erros

O `routing` **nunca** lança exceção para fora do callback MQTT: tópico fora do formato,
JSON inválido, payload não-objeto, `object`/`time` ausentes, identidade divergente ou
payload acima de `MAX_PAYLOAD_BYTES` geram `warning` e a mensagem é descartada. JSON com
`NaN`/`Infinity` é rejeitado (`parse_constant`). A conexão com o RabbitMQ é reprocessada
com backoff até `RABBIT_CONNECT_MAX_ATTEMPTS`; falha de publicação é logada sem derrubar
o consumidor.

A entrega é **at-least-once**: o ack MQTT (QoS 1, `manual_ack`) só é dado depois que o
RabbitMQ confirma a publicação. Se o broker estiver indisponível, a mensagem fica sem
ack e é reentregue; uma republicação após timeout/nack pode duplicar. Consumidores
devem ser idempotentes.

O `telemetry_consumer` garante idempotência pelo índice único `(dev_eui, time,
event_type)`. O ack AMQP só ocorre após o `INSERT`; erro transitório de banco gera
retry (`CONSUMER_MAX_RETRIES` com backoff) e, esgotado ou payload inválido, a mensagem
vai para a DLQ `linx.telemetry.{app_id}.dlq` e recebe ack.

> **Status de execução:** o pipeline está implementado em `middleware/services/routing`
> e no `client/services/telemetry_consumer`. O `routing` e o `telemetry_consumer`
> sobem na montagem de teste de integração
> (`tests/integration/telemetry/docker-compose.stack.yml`), com o `rabbitmq` do
> stack base e o Mosquitto do `infra` na rede `linx-network`. O `routing` publica
> no exchange do tenant (`linx.telemetry.{app_id}`); o `telemetry_consumer` sobe
> junto de `timescaledb` e consome a fila do tenant com credencial própria. O
> `control_api` provisiona essa credencial na criação da aplicação (management
> API do RabbitMQ). A ingestão REST via `POST /ingest` foi **removida**: o
> RabbitMQ é o único caminho de ingestão.
> Detalhes de isolamento: `docs/telemetry-consumer/rabbitmq-isolation.md`.

### 5.5 Health check do tenant

O `telemetry_consumer` expõe `GET /health` público para o healthcheck do
container e para o plano de controle detectar tenant degradado. O endpoint
executa `SELECT 1` no TimescaleDB e consulta o estado do consumidor:

```json
{
  "status": "ok",
  "db": true,
  "db_ok": true,
  "mqtt": true,
  "rabbitmq_connected": true,
  "processed": 0,
  "failed": 0,
  "last_processed_at": null,
  "ws_connections": 0
}
```

- Banco e consumidor ok → `200` + `status: "ok"`.
- Banco indisponível ou consumidor desconectado → `503` + `status: "degraded"`.
- `db` reflete o resultado real do `SELECT 1` (não apenas a existência do pool).
  Se o pool estiver saturado ou o `SELECT 1` exceder o timeout, o endpoint faz
  uma probe dedicada no banco antes de marcar `db: false`.
- Quando o pool não existe (banco caiu no startup), o health tenta recriá-lo
  antes da checagem, sem depender de tráfego de mensagens.
- `mqtt` reflete a conexão do consumidor de entrada. Após a migração para
  RabbitMQ (#192), ele representa a conexão AMQP, não um cliente MQTT direto.
- `db_ok` e `rabbitmq_connected` são aliases mantidos para compatibilidade.
- `last_error` não é exposto no endpoint público; fica apenas nos logs.
- `503/degraded` também torna o container `unhealthy` em healthchecks que usam
  `/health`, portanto a indisponibilidade de um componente é uma mudança
  operacional explícita.

```bash
docker compose -f client/docker-compose.yml exec telemetry_consumer \
  python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/health').read().decode())"
```

---

## 6. Fluxo REST — `identity_api`

O plano de controle expõe a API REST consumida pelo frontend e por integrações. É o
primeiro ponto de comunicação de um cliente com a plataforma.

| Método   | Rota                                                  | Descrição                            |
| :------- | :---------------------------------------------------- | :----------------------------------- |
| `GET`    | `/health`                                             | Health check (`200`).                |
| `POST`   | `/api/v1/auth/login`                                  | Login e emissão do access/refresh JWT. |
| `POST`   | `/api/v1/auth/refresh`                                | Renova o access JWT (exige anti-CSRF). |
| `POST`   | `/api/v1/tenant/{id}/invite`                          | Gera convite admin-only (TTL 48h).   |

> Tenant/members, applications/status e jobs vivem no `control_api` desde as
> fases C, D e E do #334; o gateway mantém as URLs externas inalteradas.

`POST /api/v1/auth/refresh` **e** `POST /api/v1/auth/token` exigem o header
`X-Requested-With: XMLHttpRequest`, como defesa anti-CSRF do cookie de
refresh (#297). O `/api/v1/auth/token` deixou de aceitar clientes OAuth2
form "puros": integrações não-browser que usam esse endpoint precisam enviar
o header explicitamente. Ausência ou valor diferente retorna `403` com
`{"detail": "Missing or invalid anti-CSRF header"}` em ambos os endpoints. O
cookie é `HttpOnly`, `Path=/api/v1/auth`, `SameSite=Strict` em produção e com
`Secure` derivado de `SITE_URL` (esquema `https://`, case-insensitive). Em
dev/test, `SameSite=Lax` sem `Secure` permite o fluxo entre Vite/API em
origens distintas.

A autenticação é dupla: o browser envia `Authorization: Bearer <access JWT>`
(emitido por `/api/v1/auth/login` ou `/api/v1/auth/token`); chamadas
serviço-a-serviço usam `X-Service-Token`. As rotas `/api/v1/user` exigem
`is_admin`. O nginx do dashboard **não** injeta token de serviço nem no `/api`
nem no `/ws`: o WebSocket usa um ticket efêmero (`type=ws`, 60s) obtido em
`POST /api/v1/auth/ws-ticket` e validado pelo `telemetry_consumer` com
`JWT_PUBLIC_KEY`.

Os JWTs emitidos pelo `identity_api` carregam `iss=linx-identity-api` e uma
audiência por tipo: access `aud=linx-platform`, refresh
`aud=linx-identity-api` e ticket WS `aud=linx-telemetry`. O `identity_api` e o
`telemetry_consumer` exigem `exp`, `sub`, `type`, `iss` e `aud` (e `app_id` no
ticket) na validação; tokens antigos sem essas claims são rejeitados e exigem
novo login.

O `id` e o `app_id` são `UUID` v4 gerados pelo banco. O `app_id` criado aqui é o mesmo
`APP_ID` usado pelo `telemetry_consumer` (fila/binding) e pelo provisionamento dos containers.

---

## 7. Variáveis de ambiente de comunicação

As variáveis que **ligam os serviços** entre si (arquivos `.env.example` de cada módulo e
os `.env` dos stacks `linx_core`, `client` e `infra`):

| Variável                 | Serviço                    | Exemplo                                    | Descrição                                                        |
| :----------------------- | :------------------------- | :----------------------------------------- | :--------------------------------------------------------------- |
| `AGENT_REPORT_TOKEN`     | `control_api`, `tenant (agent)` | `openssl rand -hex 32`                | Token Bearer obrigatório do `ReportViolation` (mín. 32 chars, distinto dos demais tokens). |
| `APP_SERVICE_TOKEN`      | `control_api`, `telemetry_consumer`, `telemetry_edge`, `tenant_app` | derivado (HMAC) | Token Bearer por aplicação para `SyncRule`/`DeleteRule` e chamadas internas de app; derivado de `APP_SERVICE_TOKEN_PEPPER` + `APP_ID`, validado contra o token do próprio receptor. |
| `GRPC_PORT`              | `control_api`              | `50051`                                    | Porta de bind do servidor gRPC (`ReportViolation`).              |
| `GRPC_CA_CERT_PATH`      | `control_api`              | `../certs/grpc/ca/ca.crt`                  | CA pública que assina os certificados mTLS.                      |
| `GRPC_CERT_CHAIN_PATH`   | `control_api`              | `../certs/grpc/server/server.crt`          | Certificado do servidor gRPC.                                    |
| `GRPC_PRIVATE_KEY_PATH`  | `control_api`              | `../certs/grpc/server/server.key`          | Chave privada do servidor gRPC.                                  |
| `MQTT_BROKER_HOST`       | `routing`                  | `mosquitto`                                | Host do broker MQTT (ChirpStack).                                |
| `MQTT_BROKER_PORT`       | `routing`                  | `8883`                                     | Porta TLS do broker MQTT (#81).                                  |
| `MQTT_QOS`               | `routing`                  | `1`                                        | QoS da inscrição no tópico de uplink.                            |
| `MQTT_TOPIC`             | `routing`                  | `application/+/device/+/event/up`          | Tópico MQTT de uplink.                                           |
| `RABBIT_URL`             | `routing`, `telemetry_consumer` | `amqp://linx:linx@rabbitmq:5672/%2f`  | Conexão AMQP. O `routing` usa a credencial administrativa; o `telemetry_consumer` usa a credencial do tenant (`tenant.{app_id}`). |
| `RABBIT_EXCHANGE_PREFIX` | `routing`                  | `linx.telemetry`                           | Prefixo do exchange `topic` durável por tenant (`{prefix}.{app_id}`). |
| `RABBIT_AUDIT_QUEUE`     | `routing`                  | `linx.telemetry.audit`                     | Fila durável ligada a todos os exchanges de tenant (binding `#`); leitura admin-only. |
| `RABBITMQ_MANAGEMENT_URL` | `control_api`            | `http://rabbitmq:15672`                    | Management API para provisionar usuário/permissões por tenant.   |
| `RABBITMQ_ADMIN_USER` / `RABBITMQ_ADMIN_PASSWORD` | `control_api` | `linx` / `...`              | Credencial administrativa do broker.                            |
| `RABBITMQ_TENANT_SECRET` | `control_api`             | `change-me`                                | Chave HMAC da senha determinística do usuário de tenant.         |
| `RABBIT_CONNECT_MAX_ATTEMPTS` | `routing`, `telemetry_consumer` | `5`                                | Tentativas de conexão ao RabbitMQ.                               |
| `RABBIT_CONNECT_BACKOFF_SECONDS` | `routing`, `telemetry_consumer` | `1.0`                          | Backoff (s) entre tentativas de conexão.                         |
| `RABBIT_PREFETCH_COUNT`  | `telemetry_consumer`       | `10`                                       | Mensagens em voo no consumidor.                                  |
| `CONSUMER_MAX_RETRIES`   | `telemetry_consumer`       | `3`                                        | Retries por mensagem antes da DLQ.                               |
| `CONSUMER_RETRY_BACKOFF_SECONDS` | `telemetry_consumer` | `1.0`                                   | Backoff (s) entre retries de processamento.                      |
| `MAX_PAYLOAD_BYTES`      | `routing`                  | `65536`                                    | Tamanho máximo do payload MQTT aceito.                           |
| `APP_ID`                 | `telemetry_consumer`       | `206b6a58-...`                             | Identidade da aplicação; define fila `linx.telemetry.{app_id}` e binding `application.{app_id}.#`. |
| `DB_HOST` / `DB_PORT`    | `telemetry_consumer`       | `timescaledb` / `5432`                     | Conexão com o TimescaleDB.                                       |
| `DB_USER` / `DB_PASSWORD` / `DB_NAME` | `telemetry_consumer`, `timescaledb` | `tenant` / `...` / `tenantdb` | Credenciais do banco do tenant.                        |
| `HTTP_HOST` / `HTTP_PORT` | `telemetry_consumer`      | `0.0.0.0` / `8000`                         | Bind do FastAPI de leitura.                                      |
| `DATABASE_URL`           | `control_api`, `identity_api` | `postgresql+psycopg://...@db:5432/linx` | Banco do plano de controle.                                      |
| `PROVISIONER_GRPC_HOST`  | `control_api`, `jobs_worker` | `docker_provisioner:50052` (vazio desabilita o deprovisionamento) | Endereço gRPC do provisioner.                |
| `PROVISIONER_GRPC_TIMEOUT_SECONDS` | `control_api`, `jobs_worker` | `10`                           | Timeout das chamadas `ProvisionApplication`/`DeprovisionApplication`. |
| `SERVICE_TOKEN`          | `identity_api`, `control_api` | `openssl rand -hex 32` | Token interno do header `X-Service-Token` do plano de controle. Não é compartilhado com tenants nem com o stack `client`. |
| `CONTROL_API_URL`        | `identity_api` | `http://control_api:8000` | URL interna do plano de controle para provisionar tenant no signup Cognito. No Kubernetes use o Service `control-api` (`http://control-api.linx.svc.cluster.local:8000`). |
| `CONTROL_API_TIMEOUT_SECONDS` | `identity_api` | `10` | Timeout (segundos) da chamada HTTP de provisionamento; há 1 retry apenas em timeout. |
| `TELEMETRY_SERVICE_TOKEN` | `telemetry_consumer` | `openssl rand -hex 32` | Token do REST interno de telemetria; valor distinto do `SERVICE_TOKEN` do plano de controle. |
| `APP_SERVICE_TOKEN_PEPPER` | `docker_provisioner`, `control_api`, `integration_edge` | `openssl rand -hex 32` | Pepper HMAC que deriva `APP_SERVICE_TOKEN` (base64url) por aplicação; o provisioner injeta o token derivado no container e valida `/info`; `control_api` e `integration_edge` derivam o Bearer/token interno por app. Distinto de `SERVICE_TOKEN`, `PROVISIONER_SERVICE_TOKEN` e `AGENT_REPORT_TOKEN`. Não abre o plano de controle. |
| `EDGE_SERVICE_TOKEN` | `control_api`, `integration_edge` | `openssl rand -hex 32` | Segredo HMAC das chamadas core-only sem app (timestamp+method+path+body); não é enviado como token em texto claro. |
| `PROVISIONER_SERVICE_TOKEN` | `control_api`, `jobs_worker`, `docker_provisioner` | `openssl rand -hex 32` | Token Bearer da chamada gRPC ao provisioner; distinto de `SERVICE_TOKEN` e `APP_SERVICE_TOKEN_PEPPER`, nunca injetado no tenant. |
| `JWT_PRIVATE_KEY` | `identity_api` | par RSA gerado com `openssl genpkey` | Chave privada PEM (mín. 2048 bits) que assina access/refresh/ws JWT RS256. Fica em `identity_api.env`/`linx-jwt-secret`, nunca no env/Secret compartilhado. A pública correspondente vai em `JWT_PUBLIC_KEY` no `telemetry_consumer`. |
| `APP_KEY_ENCRYPTION_KEY` | `identity_api`, `control_api` | `openssl rand -base64 32` | Chave mestra AES-256-GCM para `devices.app_key`; use o mesmo valor nos dois serviços. Fica nos envs privados/`linx-app-key-secret`. |
| `DOCKER_GID`             | `docker_provisioner`       | `990`                                      | GID do grupo dono de `/var/run/docker.sock`.                     |
| `PROVISION_IMAGE`        | `docker_provisioner`       | `linx-tenant-app:latest`                   | Imagem provisionada por aplicação.                               |
| `PROVISION_PORT_MIN` / `PROVISION_PORT_MAX` | `docker_provisioner` | `8100` / `9100`                    | Range de portas publicado no host.                               |

> `SERVICE_TOKEN` precisa ser **idêntico** em `identity_api` e `control_api`;
> se os valores divergirem, a chamada interna do signup Cognito recebe 401 e o
> `identity_api` responde ao callback com 502 (`auth_error=provisioning_failed`).
> O startup não compara os segredos entre serviços, então valide isso no
> deploy/runbook.

> Em containers, os hosts são **nomes de serviço do Compose** (`db`, `control_api`,
> `telemetry_consumer`, `mosquitto`, `rabbitmq`), não `localhost`.

---

## 8. Como verificar

```bash
# 1. Subir infra (ChirpStack + Mosquitto), base (broker) e core
make up-infra
make up-base
make up-core
docker compose -f linx_core/docker-compose.yml ps   # serviços do plano de controle "Up"

# 2. Prova do gRPC mTLS: handshake com certificado do cliente
docker compose -f linx_core/docker-compose.yml logs control_api \
  | grep -i "grpc"
# ReportViolation sem AGENT_REPORT_TOKEN responde UNAUTHENTICATED.

# 3. Prova do REST: criar um tenant no banco do plano de controle
curl -i -X POST localhost:8000/api/v1/tenant/ \
  -H 'Content-Type: application/json' \
  -d '{"name": "ACME"}'
```

Verificação do pipeline MQTT → RabbitMQ → TimescaleDB (serviços `routing` e
`telemetry_consumer`):

```bash
# publica um uplink ChirpStack válido no broker MQTT do infra
set -a
source infra/.env
set +a
infra/scripts/gen-mosquitto-certs.sh  # necessário apenas na primeira vez (#81)
mosquitto_pub -h localhost -p 8883 \
  --cafile infra/configuration/mosquitto/certs/ca.crt \
  -u "$MQTT_CHIRPSTACK_USER" -P "$MQTT_CHIRPSTACK_PASSWORD" \
  -t "application/1/device/dev1/event/up" \
  -m '{"object":{"temperature":25.5},"rxInfo":[{"rssi":-70,"snr":7.5}],"time":"2026-10-08T12:00:00Z"}'
# esperado: o `routing` valida e publica o envelope no exchange `linx.telemetry`;
# o `telemetry_consumer` persiste na hypertable `telemetry` e faz broadcast no WS.

# 4. Prova da leitura: histórico persistido do tenant
# O telemetry_consumer NÃO publica a porta 8000 no host (no stack unificado
# localhost:8000 é o identity_api). Rode o curl DENTRO do container:
docker compose -f client/docker-compose.yml exec telemetry_consumer \
  python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/telemetry?limit=10').read().decode())"
# esperado: 200 {"items": [...], "next_cursor": ...}
```

---

## 9. RPCs do contrato ainda não implementados

Os RPCs abaixo já estão definidos no contrato `AgentBridge`, mas ainda **não** estão
implementados:

| RPC               | Objetivo                                                            |
| :---------------- | :------------------------------------------------------------------ |
| `IngestTelemetry` | Roteamento de telemetria do SaaS para o contêiner do tenant.        |
| `SyncRule`        | Replicar regras de negócio do SaaS para o motor de regras do tenant. |
| `ReportViolation` | Notificar o SaaS quando uma regra é violada no tenant.              |
