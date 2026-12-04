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
| **HTTP/REST** | API do plano de controle (gateway → `identity_api`/`controle_api`) e leitura de telemetria (`GET /telemetry`). |
| **MQTT**      | Ingestão de uplinks LoRaWAN publicados pelo ChirpStack (ChirpStack → `routing`).  |
| **AMQP**      | Ingestão de telemetria normalizada: exchange `topic` `linx.telemetry` do RabbitMQ → `telemetry_consumer`. |
| **WebSocket** | Leitura em tempo real de telemetria (`WS /ws/telemetry/{app_id}`).                |

### 1.1 Serviços

| Serviço (Compose) | Tecnologia            | Porta           | Papel                                                                              |
| :---------------- | :-------------------- | :-------------- | :--------------------------------------------------------------------------------- |
| `gateway`         | nginx                 | `8000` (host)   | Borda HTTP: `/api/v1/auth` → `identity_api`; `/api/v1/rules` → `controle_api`; resto → `identity_api`. |
| `identity_api`    | FastAPI (REST)        | `8000` (interna) | API do plano de controle: auth/JWT e CRUD de tenants/aplicações. Acessível pelo gateway. |
| `controle_api`    | FastAPI (REST)        | `8000` (interna) | Plano de controle novo: `POST /api/v1/rules` e replicação gRPC `SyncRule`. |
| `agent_bridge`    | gRPC (`grpcio`)       | `50051`         | **Servidor** do contrato `AgentBridge` — responde `GetAppConfig`.                   |
| `docker_provisioner` | gRPC (`grpcio`)    | `50052` (interna) | **Servidor** do contrato `DockerProvisioner` — cria/reaproveita containers por aplicação. Único com acesso ao socket Docker. |
| `client_agent`    | FastAPI               | `8001`          | Agente por tenant: cliente gRPC (`GetAppConfig`) e `GET /health`.                  |
| `routing`         | Python (paho-mqtt + pika) | —        | Ingestão: consome uplinks MQTT, valida e publica envelopes no RabbitMQ.            |
| `rabbitmq`        | RabbitMQ 3 (AMQP)     | `5672`/`15672`  | Exchange `topic` durável por tenant `linx.telemetry.{app_id}`; usuário e permissões isoladas por aplicação. |
| `telemetry_consumer` | FastAPI            | `8000` (interna, não publicada) | Ambiente isolado por aplicação: consome a fila `linx.telemetry.{app_id}` com credencial do tenant, persiste no TimescaleDB e serve `GET /telemetry`/WebSocket. Acessível apenas pela rede do Compose. |
| `db`              | PostgreSQL 15         | `5432` (interna) | Banco do plano de controle (tenants/applications).                                 |
| `timescaledb`     | TimescaleDB (pg14)    | `5432` (interna) | Série temporal isolada do tenant (hypertable `telemetry`).                          |

> O `gateway` é o único serviço do plano de controle com mapeamento no host
> (`ports: "8000:8000"`). `identity_api`, `controle_api` e
> `telemetry_consumer` escutam em `8000` **apenas dentro das redes do Compose**
> (sem `ports:`). Portanto, de fora do host, `localhost:8000` é o gateway; a
> URL externa `/api/v1/...` não muda.

### 1.2 Topologia

```mermaid
flowchart LR
    subgraph SaaS["Linx Core (plano de controle)"]
        ID["identity_api<br/>REST :8000"]
        AB["agent_bridge<br/>gRPC :50051"]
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
    CA["client_agent<br/>:8001"]
    TC["telemetry_consumer<br/>:8000"]
    TS[("timescaledb")]

    MQTT -- "uplink" --> RT
    RT -- "publish (topic)" --> RMQ
    RMQ -- "entrega (fila do tenant)" --> TC
    CA -- "gRPC GetAppConfig" --> AB
    TC --> TS
    TC -. "GET /telemetry, WS" .-> FE["frontend"]
```

---

## 2. Mapa de comunicação

Resumo de **quem fala com quem**, por qual protocolo e em que momento:

| Origem                          | Destino                          | Protocolo             | Porta   | Propósito                                              | Momento       |
| :------------------------------ | :------------------------------- | :-------------------- | :------ | :----------------------------------------------------- | :------------ |
| `client_agent`                  | `agent_bridge`                   | gRPC                  | `50051` | `GetAppConfig` sob demanda (com cache) e health check  | startup / on-demand |
| `jobs_worker`                   | `docker_provisioner`             | gRPC                  | `50052` | `ProvisionApplication` (cria/reaproveita container)    | job de provisionamento |
| `identity_api`                  | `docker_provisioner`             | gRPC                  | `50052` | `DeprovisionApplication` (remove container e rede)     | delete da aplicação |
| `docker_provisioner`            | Docker daemon                    | Docker API            | socket  | Criar/remover rede e container; publicar porta         | sob demanda   |
| Broker MQTT                     | `routing`                        | MQTT/TLS              | `8883`  | Receber uplinks LoRaWAN do ChirpStack                  | contínuo      |
| `routing`                       | `rabbitmq` (exchange `linx.telemetry.{app_id}`) | AMQP            | `5672`  | Publicar envelope normalizado (routing key por tópico) | por uplink    |
| `rabbitmq` (fila do tenant)     | `telemetry_consumer`             | AMQP                  | `5672`  | Entregar envelope na fila `linx.telemetry.{app_id}` (credencial do tenant) | por evento    |
| `telemetry_consumer`            | `timescaledb`                    | PostgreSQL (`asyncpg`)| `5432`  | `INSERT` idempotente e `SELECT` na hypertable `telemetry` | por evento / leitura |
| `agent_bridge` / `identity_api` | `db`                             | PostgreSQL            | `5432`  | Ler/escrever o plano de controle                       | contínuo      |
| Clientes na rede do Compose     | `telemetry_consumer`             | HTTP/REST + WebSocket | `8000` (interna) | Histórico (`GET /telemetry`) e stream (`WS /ws/telemetry/{app_id}`) | sob demanda / contínuo |
| Frontend / clientes externos    | `gateway`                        | HTTP/REST             | `8000` (host) | `/api/v1/auth` → `identity_api`; `/api/v1/rules` → `controle_api`; resto → `identity_api` | sob demanda   |
| `controle_api`                  | tenant (agent gRPC)              | gRPC                  | configurável | `SyncRule` (emissor; receptor é a issue #98)            | ao criar regra / retry |

> **Direção do gRPC:** o contrato é único (`AgentBridge`), mas cada lado hospeda o RPC
> que lhe cabe. O **SaaS** hospeda `GetAppConfig` (em `agent_bridge`) e o `client_agent`
> é o cliente que o consome. Os demais RPCs do contrato ainda não estão implementados.

> **Isolamento de rede:** cada aplicação provisionada recebe uma rede bridge
> exclusiva `linx-app-<app_id>`, com labels de gerenciamento. O
> `DeprovisionApplication` remove o container e depois a rede; a rede não é
> apagada se ainda tiver endpoints ou pertencer a outra aplicação. Assim, um
> container da aplicação A não tem rota direta para containers da aplicação B.

---

## 3. Contrato gRPC — `AgentBridge`

O contrato é versionado na raiz do repositório em [`proto/linx_agent.proto`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/main/proto/linx_agent.proto)
e é **compartilhado** entre o Linx Core e o Client Agent. Os stubs Python são
gerados por `scripts/gen_proto.sh` no pacote compartilhado `linx_shared.grpc`;
o Client Agent consome esse pacote via path dependency (#215).

- **Pacote:** `linx`
- **Proto:** `proto3`
- **Serviço:** `AgentBridge`

### 3.1 RPCs

| RPC               | Request          | Response    | Direção                    | Status                              |
| :---------------- | :--------------- | :---------- | :------------------------- | :---------------------------------- |
| `GetAppConfig`    | `AppId`          | `AppConfig` | Cliente → SaaS             | **Implementado e em uso**           |
| `IngestTelemetry` | `TelemetryEvent` | `Ack`       | SaaS → Cliente             | Não implementado                    |
| `SyncRule`        | `Rule`           | `Ack`       | SaaS → Cliente             | Emissor no `controle_api` (#90); receptor no tenant (#98) |
| `ReportViolation` | `Violation`      | `Ack`       | Cliente → SaaS             | Placeholder (retorna `ok=false`)    |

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

## 4. Fluxo gRPC: `GetAppConfig`

Este é o fluxo de comunicação gRPC entre o `client_agent` e o SaaS.

### 4.1 Sequência

```mermaid
sequenceDiagram
    autonumber
    participant CA as client_agent (cliente gRPC)
    participant AB as agent_bridge (SaaS, servidor gRPC)
    participant DB as db (PostgreSQL)

    Note over CA: startup (lifespan do FastAPI)
    CA->>AB: check_connectivity (channel_ready)
    Note over CA: estado exposto em GET /health
    CA->>AB: GetAppConfig(AppId{app_id}) sob demanda
    AB->>AB: valida UUID do app_id
    AB->>DB: SELECT application WHERE id = app_id
    DB-->>AB: Application
    AB-->>CA: AppConfig{app_id, db_host, db_port, db_name, db_user, db_password, mqtt_topic}
    Note over CA: cache TTL de 60 s por app_id
```

### 4.2 Quem chama

**`client_agent` (conectividade e cache).** É o único cliente gRPC restante. No startup
ele apenas valida a conectividade com o SaaS (`check_connectivity`) e expõe o resultado
em `GET /health`. Quando precisa da configuração de um tenant, resolve
`GetAppConfig(app_id)` **sob demanda**, com **cache de 60 s** (`CONFIG_CACHE_TTL_SECONDS`).

> O `telemetry_consumer` **não** usa gRPC: é um serviço por tenant, configurado por env
> (`APP_ID`, `RABBIT_URL`, `DB_*`), dono da própria fila e do pool do TimescaleDB.

### 4.3 Resolução no servidor (`agent_bridge`)

O servicer `AgentBridgeServicer.GetAppConfig`:

1. Converte `request.app_id` para `UUID` — erro de formato → `INVALID_ARGUMENT`.
2. Consulta a tabela `application` no `db` do plano de controle.
3. Monta o `AppConfig` a partir da `DATABASE_URL` configurada no `agent_bridge` (host,
   porta, nome, usuário, senha) e deriva o `mqtt_topic` como
   `application/{app_id}/device/+/event/up`.

### 4.4 Exemplo de chamada e resposta

Request (`AppId`):

```text
app_id: "206b6a58-532c-47af-a4c9-258ddb171e73"
```

Response (`AppConfig`):

```text
app_id: "206b6a58-532c-47af-a4c9-258ddb171e73"
db_host: "db"
db_port: 5432
db_name: "linx"
db_user: "linx"
db_password: "<segredo>"
mqtt_topic: "application/206b6a58-532c-47af-a4c9-258ddb171e73/device/+/event/up"
```

Log esperado no `client_agent` (`docker compose logs client_agent`):

```text
INFO agent.main Linx Core acessível em agent_bridge:50051
```

> Por segurança, `db_user`, `db_password` e `db_name` **não** são logados nem expostos.
>
> No estado atual, os campos `db_*` refletem a `DATABASE_URL` do plano de controle
> configurada no `agent_bridge`. O `client_agent` usa o `AppConfig` sob demanda com cache;
> o `telemetry_consumer` monta seu pool do TimescaleDB a partir das variáveis `DB_*`
> (não consome o `AppConfig`).

### 4.5 Tratamento de erros

| Situação                                  | Status gRPC         | Comportamento                                                  |
| :---------------------------------------- | :------------------ | :------------------------------------------------------------- |
| `app_id` não é UUID válido                | `INVALID_ARGUMENT`  | `client_agent` loga erro e segue (degradação graciosa).        |
| Aplicação não encontrada                  | `NOT_FOUND`         | Idem.                                                          |
| `db` indisponível                         | `UNAVAILABLE`       | Idem.                                                          |
| SaaS inacessível / timeout                | `UNAVAILABLE`       | `client_agent` marca `saas_grpc: false` em `/health`.          |

Em todos os casos o serviço **não** deixa de subir — a configuração vinda por env é
mantida como fallback.

### 4.6 Segurança — mTLS obrigatório (#82)

O canal `client_agent → agent_bridge` usa **mTLS**: as duas pontas apresentam
certificado assinado pela mesma CA. O servidor chama
`grpc.ssl_server_credentials(..., root_certificates=ca, require_client_auth=True)` e
o cliente `grpc.ssl_channel_credentials(root_certificates=ca,
certificate_chain=client.crt, private_key=client.key)`. Um cliente sem
certificado válido é rejeitado no handshake — antes mesmo da validação do
`AGENT_SERVICE_TOKEN`, que continua como segunda camada.

O handshake negocia **TLS 1.3** por default. O `grpcio` Python 1.84 não expõe
versão mínima/máxima de TLS nas credenciais de servidor, então um cliente que
ofereça apenas TLS 1.2 ainda é aceito; desligar 1.2 no servidor gRPC depende das
PRs upstream [`grpc/grpc#43074`](https://github.com/grpc/grpc/pull/43074)
(core server credentials) e
[`grpc/grpc#43080`](https://github.com/grpc/grpc/pull/43080) (migração Python).
A [`grpc/grpc#43045`](https://github.com/grpc/grpc/pull/43045) cobre apenas
canais client. A borda HTTPS do dashboard é TLS 1.3-only (#78).

Os certificados são gerados por `scripts/gen-grpc-certs.sh` e ficam em
`certs/grpc/` (ignorados pelo Git). A chave da CA (`certs/grpc/ca/ca.key`) fica
no host e **nunca** é montada em container — apenas a CA pública e o par de cada
ponta são distribuídos. Configure os cinco caminhos apontando para `certs/grpc/`;
configuração parcial aborta o startup.

```bash
bash scripts/gen-grpc-certs.sh   # gera CA + certificado do servidor + par cliente
# Dev local: configure linx_core/.env e o client_agent; a cada chamada
# autenticada o servidor emite:
#   Handshake mTLS confirmado: peer=linx-client-agent transport=ssl
```

Sem nenhum caminho de certificado configurado o canal volta a `insecure_channel`
(com warning no log) — comportamento restrito a desenvolvimento local.
Mesmo com mTLS, a porta `50051` não é publicada no host e o Security Group deve
continuar restrito ao IP do `client_agent` — **nunca** `0.0.0.0/0`.

> **Pendência:** a montagem dos certificados em container/Kubernetes
> (`infra/kubernetes/base/agent-bridge.yaml`, que ainda não tem contraparte
> `client_agent`) fica como follow-up; o `deploy/docker-compose.yml` legado foi
> removido no #300.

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
namespace `^linx\.telemetry\.{app_id}(\.|$)`, provisionado pelo `identity_api` na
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
> `identity_api` provisiona essa credencial na criação da aplicação (management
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
| `POST`   | `/api/v1/tenant/`                                     | Cria um tenant (`201` + `id` UUID).  |
| `GET`    | `/api/v1/tenant/`                                     | Lista tenants.                       |
| `GET`    | `/api/v1/tenant/{id}`                                 | Busca tenant por `id`.               |
| `PATCH`  | `/api/v1/tenant/{id}`                                 | Atualiza tenant.                     |
| `DELETE` | `/api/v1/tenant/{id}`                                 | Remove tenant (`204`).               |
| `POST`   | `/api/v1/tenant/{id}/applications`                    | Cria application no tenant.          |
| `GET`    | `/api/v1/tenant/{id}/applications`                    | Lista applications do tenant.        |
| `GET`    | `/api/v1/tenant/{id}/applications/{app_id}`           | Busca application.                   |
| `PATCH`  | `/api/v1/tenant/{id}/applications/{app_id}`           | Atualiza application.                |
| `DELETE` | `/api/v1/tenant/{id}/applications/{app_id}`           | Remove application (`204`).          |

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
novo login. O `client_agent`, depreciado junto com o `agent_bridge`, não faz
parte deste endurecimento e foi deixado intocado; como o `python-jose` rejeita
`aud` sem `audience`, os novos access tokens retornam `401` nele até o serviço
ser removido. Desative o `client_agent` antes do deploy do `identity_api` ou
aceite o `401` em `/api/v1/agent/me`.

O `id` e o `app_id` são `UUID` v4 gerados pelo banco. O `app_id` criado aqui é o mesmo
`APP_ID` usado pelo `telemetry_consumer` (fila/binding) e pelo `client_agent` para
resolver a configuração via gRPC.

---

## 7. Variáveis de ambiente de comunicação

As variáveis que **ligam os serviços** entre si (arquivos `.env.example` de cada módulo e
os `.env` dos stacks `linx_core`, `client` e `infra`):

| Variável                 | Serviço                    | Exemplo                                    | Descrição                                                        |
| :----------------------- | :------------------------- | :----------------------------------------- | :--------------------------------------------------------------- |
| `SAAS_GRPC_HOST`         | `client_agent`             | `agent_bridge:50051`                       | Endereço do servidor gRPC do SaaS.                               |
| `GRPC_PORT`              | `agent_bridge`             | `50051`                                    | Porta de bind do servidor gRPC.                                  |
| `GRPC_CA_CERT_PATH`      | `agent_bridge`, `client_agent` | `../certs/grpc/ca/ca.crt` (core) / `../../../certs/grpc/ca/ca.crt` (client_agent) | CA pública que assina os certificados mTLS.                      |
| `GRPC_CERT_CHAIN_PATH`   | `agent_bridge`             | `../certs/grpc/server/server.crt`          | Certificado do servidor gRPC.                                    |
| `GRPC_PRIVATE_KEY_PATH`  | `agent_bridge`             | `../certs/grpc/server/server.key`          | Chave privada do servidor gRPC.                                  |
| `GRPC_CLIENT_CERT_PATH`  | `client_agent`             | `../../../certs/grpc/client/client.crt`    | Certificado do cliente gRPC.                                     |
| `GRPC_CLIENT_KEY_PATH`   | `client_agent`             | `../../../certs/grpc/client/client.key`    | Chave privada do cliente gRPC.                                   |
| `GRPC_TIMEOUT_SECONDS`   | `client_agent`             | `5`                                        | Timeout das chamadas gRPC.                                       |
| `CONFIG_CACHE_TTL_SECONDS` | `client_agent`           | `60`                                       | TTL do cache de `GetAppConfig`.                                  |
| `MQTT_BROKER_HOST`       | `routing`                  | `mosquitto`                                | Host do broker MQTT (ChirpStack).                                |
| `MQTT_BROKER_PORT`       | `routing`                  | `8883`                                     | Porta TLS do broker MQTT (#81).                                  |
| `MQTT_QOS`               | `routing`                  | `1`                                        | QoS da inscrição no tópico de uplink.                            |
| `MQTT_TOPIC`             | `routing`                  | `application/+/device/+/event/up`          | Tópico MQTT de uplink.                                           |
| `RABBIT_URL`             | `routing`, `telemetry_consumer` | `amqp://linx:linx@rabbitmq:5672/%2f`  | Conexão AMQP. O `routing` usa a credencial administrativa; o `telemetry_consumer` usa a credencial do tenant (`tenant.{app_id}`). |
| `RABBIT_EXCHANGE_PREFIX` | `routing`                  | `linx.telemetry`                           | Prefixo do exchange `topic` durável por tenant (`{prefix}.{app_id}`). |
| `RABBIT_AUDIT_QUEUE`     | `routing`                  | `linx.telemetry.audit`                     | Fila durável ligada a todos os exchanges de tenant (binding `#`); leitura admin-only. |
| `RABBITMQ_MANAGEMENT_URL` | `identity_api`            | `http://rabbitmq:15672`                    | Management API para provisionar usuário/permissões por tenant.   |
| `RABBITMQ_ADMIN_USER` / `RABBITMQ_ADMIN_PASSWORD` | `identity_api` | `linx` / `...`              | Credencial administrativa do broker.                            |
| `RABBITMQ_TENANT_SECRET` | `identity_api`             | `change-me`                                | Chave HMAC da senha determinística do usuário de tenant.         |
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
| `DATABASE_URL`           | `agent_bridge`, `identity_api` | `postgresql+psycopg://...@db:5432/linx` | Banco do plano de controle.                                      |
| `PROVISIONER_GRPC_HOST`  | `identity_api`, `jobs_worker` | `docker_provisioner:50052` (vazio desabilita o deprovisionamento) | Endereço gRPC do provisioner.                |
| `PROVISIONER_GRPC_TIMEOUT_SECONDS` | `identity_api`, `jobs_worker` | `10`                           | Timeout das chamadas `ProvisionApplication`/`DeprovisionApplication`. |
| `SERVICE_TOKEN`          | `identity_api` | `openssl rand -hex 32` | Token interno do header `X-Service-Token` do plano de controle. Não é compartilhado com tenants nem com o stack `client`. |
| `TELEMETRY_SERVICE_TOKEN` | `telemetry_consumer` | `openssl rand -hex 32` | Token do REST interno de telemetria; valor distinto do `SERVICE_TOKEN` do plano de controle. |
| `TENANT_SERVICE_TOKEN`   | `docker_provisioner`, `tenant_app` | `openssl rand -hex 32` | Token injetado no container do tenant e validado em `/info`; distinto de `SERVICE_TOKEN` e `PROVISIONER_SERVICE_TOKEN`. Não abre o plano de controle. |
| `PROVISIONER_SERVICE_TOKEN` | `identity_api`, `jobs_worker`, `docker_provisioner` | `openssl rand -hex 32` | Token Bearer da chamada gRPC ao provisioner; distinto de `SERVICE_TOKEN` e `TENANT_SERVICE_TOKEN`, nunca injetado no tenant. |
| `JWT_PRIVATE_KEY` | `identity_api` | par RSA gerado com `openssl genpkey` | Chave privada PEM (mín. 2048 bits) que assina access/refresh/ws JWT RS256. Fica em `identity_api.env`/`linx-jwt-secret`, nunca no env/Secret compartilhado. A pública correspondente vai em `JWT_PUBLIC_KEY` no `client_agent` e no `telemetry_consumer`. |
| `DOCKER_GID`             | `docker_provisioner`       | `990`                                      | GID do grupo dono de `/var/run/docker.sock`.                     |
| `PROVISION_IMAGE`        | `docker_provisioner`       | `linx-tenant-app:latest`                   | Imagem provisionada por aplicação.                               |
| `PROVISION_PORT_MIN` / `PROVISION_PORT_MAX` | `docker_provisioner` | `8100` / `9100`                    | Range de portas publicado no host.                               |

> Em containers, os hosts são **nomes de serviço do Compose** (`db`, `agent_bridge`,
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
docker compose -f linx_core/docker-compose.yml logs agent_bridge \
  | grep -i "grpc"
docker compose -f linx_core/docker-compose.yml logs agent_bridge \
  | grep "Handshake mTLS confirmado"
# Sem certificado válido, o handshake é recusado (UNAVAILABLE no cliente).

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
