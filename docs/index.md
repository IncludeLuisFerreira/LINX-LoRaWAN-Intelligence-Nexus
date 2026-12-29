# LINX — LoRaWAN Intelligence Nexus

![Platform](https://img.shields.io/badge/platform-AWS%20Cloud-orange)
![LoRaWAN](https://img.shields.io/badge/radio-LoRaWAN%20AU915-blue)
![ChirpStack](https://img.shields.io/badge/network-ChirpStack%20v4-purple)
![Docker](https://img.shields.io/badge/infra-Docker%20Compose-2496ED)

## Visão Geral

LINX é uma plataforma SaaS IoT distribuída para aquisição, processamento e visualização de dados de dispositivos LoRaWAN. A arquitetura é 100% cloud-native (AWS), com isolamento por aplicação: cada cliente recebe um ambiente Docker dedicado na nuvem com banco de dados e motor de regras próprios.

A conectividade LoRaWAN é provida pela rede de Gateways operada pela própria startup — o cliente instala apenas os sensores.

### Modos de operação

O LINX opera em duas modalidades sobre a mesma base (gateways compartilhados → ChirpStack → MQTT → `routing` → RabbitMQ por tenant):

| Modo | Consumo | Responsabilidade do cliente |
| --- | --- | --- |
| **SaaS plug-and-play** | Dashboard, regras, alertas e downlink no console | Instalar sensores e operar pelo console |
| **Infra/headless** | API externa, webhooks e SSE no próprio sistema ou de terceiros | Integrar servidor-a-servidor e guardar credenciais em cofre de segredos |

A LINX opera gateways, Network Server, ingestão, armazenamento isolado e API externa. Clientes Infra/headless podem ainda conectar rede própria por `network_connections` (`chirpstack`, `ttn`, `everynet` ou `generic_ingest`) com token de ingestão dedicado. Veja [Modos de operação](arquitetura/modos-operacao.md), [Referência OpenAPI](api-externa/openapi.md) e [Guia de integração](api-externa/integration-guide.md).

**Subsistemas:**

- `linx_core/` — Microsserviços do plano de controle: `shared/` (biblioteca comum `linx_shared`) e `services/` com:
  - `identity_api/` — REST de identidade, tenants, catálogo e autenticação (Cognito/Auth0).
  - `control_api/` — REST+gRPC de regras, alertas, devices, applications e jobs; integra com ChirpStack/MQTT.
  - `docker_provisioner/` — gRPC que provisiona o ambiente Docker por aplicação.
  - `jobs_worker/` — worker assíncrono de provisionamento e jobs (com eleição de líder no Kubernetes).
  - `jobs_status_worker/` — consumidor de eventos de status dos jobs.
  - `notifications_api/` — serviço interno de notificações (Telegram + SMTP).
  - `integration_edge/` — borda da API externa headless, autenticada por credenciais de integração; resolve o `telemetry_edge` de cada tenant no `control_api`.
- `middleware/` — Camada de middleware: `services/routing/` roteia uplinks MQTT do ChirpStack para a exchange RabbitMQ do tenant. A validação de credenciais do plano de controle fica no `identity_api` (`linx_core/`).
- `client/` — Ambiente isolado do cliente: dashboard (`frontend/`), consumidor de telemetria (`services/telemetry_consumer/`), borda de leitura por tenant (`services/telemetry_edge/`, incluindo o endpoint externo `GET /ext/telemetry`) e TimescaleDB (`db/`).
- `infra/` — Infraestrutura base: stack ChirpStack v4 dockerizada (Network Server, Gateway Bridge, MQTT, PostgreSQL), manifests Kubernetes em `kubernetes/` e cluster K3s em Terraform em `terraform/`.
- `proto/` — Contratos gRPC compartilhados (`linx_agent.proto` e `linx_docker_provisioner.proto`).

> Documentação completa do produto: [`PRD_PLATAFORMA_IOT.md`](PRD_PLATAFORMA_IOT.md)

### Documentação por serviço

Os READMEs ficam junto do código, em `linx_core/services/`, `middleware/services/`
e `client/services/` (o MkDocs deste `docs/` cobre a visão de arquitetura e os
runbooks). Índice rápido:

| Serviço | README |
| --- | --- |
| `identity_api` | [linx_core/services/identity_api](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/identity_api/README.md) |
| `control_api` | [linx_core/services/control_api](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/control_api/README.md) |
| `docker_provisioner` | [linx_core/services/docker_provisioner](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/docker_provisioner/README.md) |
| `jobs_worker` | [linx_core/services/jobs_worker](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/jobs_worker/README.md) |
| `jobs_status_worker` | [linx_core/services/jobs_status_worker](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/jobs_status_worker/README.md) |
| `notifications_api` | [linx_core/services/notifications_api](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/notifications_api/README.md) |
| `integration_edge` | [linx_core/services/integration_edge](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/linx_core/services/integration_edge/README.md) |
| `routing` | [middleware/services/routing](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/middleware/services/routing/README.md) |
| `telemetry_consumer` | [client/services/telemetry_consumer](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/services/telemetry_consumer/README.md) |

Infra e ferramentas: [infra](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/infra/README.md),
[Kubernetes](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/infra/kubernetes/README.md),
[Terraform](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/infra/terraform/README.md),
[scripts](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/scripts/README.md) e
[testes de integração](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/tests/README.md).

---

## Estrutura do Repositório

```
LINX/
├── linx_core/              # Microsserviços do plano de controle
│   ├── services/
│   │   ├── identity_api/       #   REST (FastAPI)      :8000 interno
│   │   ├── control_api/        #   REST :8002 + gRPC 50051
│   │   ├── docker_provisioner/ #   gRPC de provisionamento por aplicação
│   │   ├── jobs_worker/        #   jobs assíncronos + eleição de líder
│   │   ├── jobs_status_worker/ #   eventos de status dos jobs
│   │   ├── notifications_api/  #   notificações (Telegram + SMTP)
│   │   └── integration_edge/   #   API externa headless
│   └── shared/             #   biblioteca comum (linx_shared)
├── middleware/             # Middleware: roteamento de uplinks
│   └── services/
│       └── routing/        #   Roteamento de uplinks MQTT -> RabbitMQ
├── client/                 # Ambiente isolado do cliente (Docker)
│   ├── frontend/           #   Dashboard web (React + Vite + TailwindCSS)
│   ├── services/           #   telemetry_consumer (ingestão AMQP + REST/WS) e telemetry_edge (por tenant)
│   └── db/                 #   Schema TimescaleDB
├── infra/                  # Infraestrutura base (Compose, Kubernetes e Terraform)
│   ├── docker-compose.yml         # Stack completa ChirpStack v4
│   ├── docker-compose.base.yml    # Base dev: PostgreSQL 15 + Redis 7 + Mosquitto + RabbitMQ
│   ├── configuration/      # chirpstack, gateway-bridge, mosquitto, postgresql
│   ├── scripts/            # certificados MQTT/gRPC e sync de segredos
│   ├── kubernetes/         # Manifestos K8s (kustomize) e overlays
│   └── terraform/          # Cluster K3s na AWS Sandbox
├── proto/                  # Contratos gRPC (AgentBridge + DockerProvisioner)
├── scripts/                # bootstrap, geração de stubs/certs, guardas de CI, backup
├── tests/                  # Testes de integração ponta-a-ponta
├── website/                # Site institucional (Astro)
├── docs/                   # Documentação (MkDocs)
├── PRD_PLATAFORMA_IOT.md
└── README.md
```

---

## Quickstart — Subindo o Network Server (ChirpStack)

O ChirpStack é a base de toda a infraestrutura LoRaWAN. Siga estes passos para colocá-lo no ar localmente.

### Pré-requisitos

- Docker e Docker Compose instalados
- Portas `8080` (ChirpStack UI), `1700/udp` (Gateway Bridge) e `8883` (MQTT over TLS) livres; a `1883` plaintext foi removida (#81)

### 1. Subir os serviços

```bash
make up
```
ou

```bash
bash scripts/bootstrap-network.sh   # cria a rede compartilhada
docker compose -f infra/docker-compose.yml up -d
```

Verifique se todos os contêineres estão saudáveis:

```bash
docker compose -f infra/docker-compose.yml ps
```

Acesse a UI em `http://localhost:8080` — login: `admin` / senha: `admin`.

#### Referência: `docker-compose.yml`

O compose sobe os seguintes serviços:

```yaml
services:
  chirpstack:
    image: chirpstack/chirpstack:4
    command: -c /etc/chirpstack
    restart: unless-stopped
    volumes:
      - ./configuration/chirpstack:/etc/chirpstack
    depends_on:
      - postgres
      - mosquitto
      - redis
    environment:
      - MQTT_BROKER_HOST=mosquitto
      - REDIS_HOST=redis
      - POSTGRESQL_HOST=postgres
    ports:
      - "8080:8080"

  chirpstack-gateway-bridge:
    image: chirpstack/chirpstack-gateway-bridge:4
    restart: unless-stopped
    ports:
      - "1700:1700/udp"
    volumes:
      - ./configuration/chirpstack-gateway-bridge:/etc/chirpstack-gateway-bridge
    environment:
      - INTEGRATION__MQTT__EVENT_TOPIC_TEMPLATE=au915_0/gateway/{{ .GatewayID }}/event/{{ .EventType }}
      - INTEGRATION__MQTT__STATE_TOPIC_TEMPLATE=au915_0/gateway/{{ .GatewayID }}/state/{{ .StateType }}
      - INTEGRATION__MQTT__COMMAND_TOPIC_TEMPLATE=au915_0/gateway/{{ .GatewayID }}/command/#
    depends_on:
      - mosquitto

  chirpstack-rest-api:
    image: chirpstack/chirpstack-rest-api:4
    restart: unless-stopped
    command: --server chirpstack:8080 --bind 0.0.0.0:8090 --insecure
    ports:
      - "8090:8090"
    depends_on:
      - chirpstack

  postgres:
    image: postgres:14-alpine
    restart: unless-stopped
    volumes:
      - ./configuration/postgresql/initdb:/docker-entrypoint-initdb.d
      - postgresqldata:/var/lib/postgresql/data
    environment:
      - POSTGRES_USER=chirpstack
      - POSTGRES_PASSWORD=chirpstack
      - POSTGRES_DB=chirpstack

  redis:
    image: redis:7-alpine
    restart: unless-stopped
    command: redis-server --save 300 1 --save 60 100 --appendonly no
    volumes:
      - redisdata:/data

  mosquitto:
    image: eclipse-mosquitto:2
    restart: unless-stopped
    ports:
      - "8883:8883"
    volumes:
      - ./configuration/mosquitto/config/:/mosquitto/config/
      # gere antes: infra/scripts/gen-mosquitto-certs.sh (#81)
      # so os arquivos do broker; a ca.key fica em configuration/mosquitto/private/
      - ./configuration/mosquitto/certs/ca.crt:/mosquitto/certs/ca.crt:ro
      - ./configuration/mosquitto/certs/server.crt:/mosquitto/certs/server.crt:ro
      - ./configuration/mosquitto/certs/server.key:/mosquitto/certs/server.key:ro

volumes:
  postgresqldata:
  redisdata:
```

> Os topic templates do gateway bridge usam o prefixo `au915_0` (região AU915).

> O `mosquitto` do `infra` entra na rede nomeada `linx-network`. O `routing`
> consome esse broker pela rede compartilhada (#188). A suíte de integração
> monta `routing` + `telemetry_consumer` e sobe o Mosquitto do `infra` na mesma
> rede. `make up-infra` e `make up-base` garantem a rede com
> `scripts/bootstrap-network.sh`.

#### Referência: `configuration/chirpstack/chirpstack.toml`

```toml
[logging]
  level="info"

[postgresql]
  dsn="postgres://chirpstack:chirpstack@$POSTGRESQL_HOST/chirpstack?sslmode=disable"

[redis]
  servers=["redis://$REDIS_HOST/"]

[network]
  net_id="000000"
  enabled_regions=[
    "as923", "as923_2", "as923_3", "as923_4",
    "au915_0",
    "cn470_10", "cn779", "eu433", "eu868",
    "in865", "ism2400", "kr920", "ru864",
    "us915_0", "us915_1",
  ]

[api]
  bind="0.0.0.0:8080"
  secret="you-must-replace-this"

[integration]
  enabled=["mqtt"]
  [integration.mqtt]
    server="ssl://$MQTT_BROKER_HOST:8883/"
    ca_cert="/mosquitto/certs/ca.crt"
    json=true
    event_topic="application/{{application_id}}/device/{{dev_eui}}/event/{{event}}"

[gateway.backend]
  type="mqtt"
  [gateway.backend.mqtt]
    server="ssl://$MQTT_BROKER_HOST:8883/"
    ca_cert="/mosquitto/certs/ca.crt"
    event_topic_prefix="au915_1"
    command_topic_prefix="au915_1"
```

#### Referência: `configuration/chirpstack/region_au915_0.toml`

Copiado de `region_au915_0.toml.example` (parte do repositório oficial ChirpStack Docker). Contém as configurações de canal, potência, SF e duty cycle para a banda AU915.

> **Ajuste para gateway monocanal (OTAA):** em `[regions.network]` force o servidor a responder somente na RX1 em 916,8 MHz/SF7 — combinação que o gateway monocanal consegue transmitir:
> `rx_window=1`, `enabled_uplink_channels=[8]`, `rx2_dr=5`, `rx2_frequency=916800000`, `adr_disabled=true`, `min_dr=5`, `max_dr=5`.

### 2. Criar o Gateway Profile

1. Navegue até **Gateways → Gateway Profiles → Add**
2. Nome: `Meu-Gateway`
3. Region: `au915_0`
4. Salve.

### 3. Criar o Device Profile

1. **Device Profiles → Add**
2. Nome: `Meu-EndDevice`
3. Region: `au915_0`
4. MAC version: `LoRaWAN 1.0.3` / Revision: `B`
5. Supports OTA: **marcado**
6. ADR: **desabilitado**
7. Salve.

### 4. Registrar um dispositivo (OTAA)

1. **Devices → Add**
2. Selecione o Device Profile criado acima.
3. Preencha DevEUI, AppEUI e AppKey com os mesmos valores do firmware do sensor.
4. Salve — o ChirpStack aguardará o Join Request do dispositivo.

> Em OTAA **não** há DevAddr/NwkSKey/AppSKey fixos no ChirpStack — eles são derivados pelo servidor no momento do join. Deixe **Disable frame-counter validation** desmarcado.

### 5. Verificar uplinks

| Onde | O que deve aparecer |
|------|---------------------|
| ChirpStack → Gateways | Gateway listado como "online" |
| ChirpStack → Devices → Events | Payload dos uplinks recebidos |
| MQTT over TLS (`localhost:8883`) | Tópico `application/+/device/+/event/up` com telemetria; use `--cafile infra/configuration/mosquitto/certs/ca.crt` |

---

### Problemas comuns

| Problema | Causa | Solução |
|----------|-------|---------|
| Gateway não conecta ao ChirpStack | IP do servidor errado na configuração do gateway | Verifique o IP da máquina com `ip a` e atualize a configuração do gateway |
| ChirpStack não recebe uplinks | Região do Gateway Profile ≠ região do `chirpstack.toml` | Use `au915_0` (ou sua região) em ambos |
| Frame counter mismatch | FCnt dessincronizado com o servidor | OTAA reinicia FCnt a cada join; se persistir, delete a sessão do device e reinicie o nó |
| Join nunca completa (OTAA) | Downlink do Join Accept fora de 916,8 MHz/SF7 | Em `region_au915_0.toml`: `rx_window=1`, `enabled_uplink_channels=[8]`, `min_dr=max_dr=5`, `adr_disabled=true` |
