<div align="center">

<img src="docs/logo.svg" alt="LINX" width="150">

# LINX — LoRaWAN Intelligence Nexus

Plataforma SaaS IoT distribuída para dados LoRaWAN, com isolamento por aplicação.

![Status](https://img.shields.io/badge/status-em%20desenvolvimento-yellow)

[![Backend CI](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/actions/workflows/backend-ci.yml/badge.svg)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/actions/workflows/backend-ci.yml)
[![Frontend CI](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/actions/workflows/frontend-ci.yml/badge.svg)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/actions/workflows/frontend-ci.yml)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15-4169E1?logo=postgresql&logoColor=white)
![LoRaWAN](https://img.shields.io/badge/radio-LoRaWAN%20AU915-blue)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

</div>

## Sobre o Projeto

O **LINX** é uma plataforma SaaS IoT para aquisição, processamento e visualização de dados de dispositivos LoRaWAN, hospedada 100% em nuvem (AWS). Ele resolve o problema das soluções IoT B2B que exigem infraestrutura local complexa, centralizando processamento e telemetria na nuvem e entregando um ambiente Docker isolado por aplicação. O público-alvo são organizações B2B — agricultura de precisão, indústria, logística e integradores de IoT — que precisam monitorar dispositivos sem manter servidores no local.

## Modos de operação

Os dois modos compartilham a mesma base: gateways LoRaWAN compartilhados da LINX → ChirpStack (Network Server) → MQTT → `routing` → RabbitMQ por tenant → telemetria isolada por aplicação.

| Modo | Como o cliente consome |
| --- | --- |
| **SaaS plug-and-play** | Dashboard, regras, alertas e downlink no console; instala apenas os sensores |
| **Infra/headless** | API externa, webhooks e SSE no próprio sistema ou de terceiros; pode conectar rede própria via `network_connections`/ingestão southbound |

A LINX opera gateways, Network Server, ingestão e armazenamento; o cliente Infra/headless integra servidor-a-servidor e consome os dados onde precisar. Responsabilidades, fluxo e contrato southbound: [Modos de operação](docs/arquitetura/modos-operacao.md) · [Guia de integração da API externa](docs/api-externa/integration-guide.md).

## Tech Stack

| Camada | Tecnologia |
| --- | --- |
| Backend | Python 3.12 · FastAPI · gRPC · SQLAlchemy · Alembic |
| Frontend | React 19 · Vite · TypeScript · Tailwind CSS |
| Dados | PostgreSQL 15 · TimescaleDB |
| Conectividade IoT | ChirpStack v4 · LoRaWAN (AU915) · MQTT |
| Infraestrutura | Docker Compose · AWS · Nginx |
| Documentação | MkDocs Material · Astro |

## Quick Start

```bash
# 1. Clonar
git clone https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus.git
cd LINX-LoRaWAN-Intelligence-Nexus

# 2. Subir a stack LoRaWAN (ChirpStack + MQTT + PostgreSQL)
make up

# 3. Backend do plano de controle (REST :8000 + :8002; gRPC interno :50051)
cd linx_core
poetry install
poetry -C shared install
poetry -C services/identity_api install
poetry -C services/control_api install
poetry -C services/docker_provisioner install
make -C .. build-tenant-image  # imagem mínima provisionada por aplicação
cp .env.example .env        # ajuste POSTGRES_PASSWORD, SERVICE_TOKEN, PROVISIONER_SERVICE_TOKEN, DOCKER_GID, CHIRPSTACK_API_TOKEN e CHIRPSTACK_USE_TLS
cp control_api.env.example control_api.env  # JWT_PUBLIC_KEY, AGENT_REPORT_TOKEN e APP_KEY_ENCRYPTION_KEY (mesmo do identity_api)
poetry run task run

# 4. Dashboard web (opcional, em outro terminal)
cd ../client/frontend
npm install
npm run dev
```

> ChirpStack UI em `http://localhost:8080` (`admin`/`admin` — **troque a senha no primeiro acesso**). REST do core em `http://localhost:8000` (`/docs`). Dashboard em `http://localhost:5173`.

## Stacks (Makefile)

Cada compose do repositório tem um target `up-<stack>` (e `down-<stack>` /
`logs-<stack>`). `make up` continua subindo só a infraestrutura base.

| Target | Compose | Conteúdo |
| --- | --- | --- |
| `make up` / `up-infra` | `infra/docker-compose.yml` | ChirpStack v4 + MQTT + PostgreSQL |
| `make up-base` | `infra/docker-compose.base.yml` | Base de dev (PostgreSQL + Redis + Mosquitto + RabbitMQ) |
| `make up-core` | `linx_core/docker-compose.yml` | Plano de controle (identity_api + control_api + docker_provisioner + jobs + db) |
| `make up-client` | `client/docker-compose.yml` | Ambiente isolado (frontend + telemetry_consumer + TimescaleDB) |
| `make build-tenant-image` | `client/tenant_app/` | Imagem mínima `linx-tenant-app:latest` usada no provisionamento |
| `make test-integration` | `tests/integration/run.sh` | Testes de integração ponta-a-ponta |

> `make up-core` e `make up-client` assumem o broker e a rede do `make up-base`
> no ar. O `infra` fornece ChirpStack e Mosquitto; o pipeline completo de
> telemetria (`routing` + `telemetry_consumer`) é montado pela suíte de
> integração em `tests/integration`.

> `make help` lista a matriz completa. Rode `make down-<stack>` para derrubar
> uma stack específica.

## Estrutura

```
LINX/
├── linx_core/     # Plano de controle (REST FastAPI + gRPC) e bordas de integração
│   ├── shared/    #   biblioteca comum (linx_shared)
│   └── services/  #   identity_api, control_api, docker_provisioner, jobs_worker,
│                  #   jobs_status_worker, integration_edge, notifications_api
├── middleware/    # Roteamento de uplinks (routing)
├── client/        # Ambiente do cliente (frontend + telemetry_consumer + telemetry_edge + tenant_app + TimescaleDB)
├── infra/         # ChirpStack v4, broker base, Kubernetes (kustomize) e Terraform
├── proto/         # Contratos gRPC compartilhados (AgentBridge + DockerProvisioner)
├── scripts/       # Bootstrap, geração de stubs/certs, guardas de CI e backup
├── tests/         # Testes de integração ponta-a-ponta
├── docs/          # Documentação (MkDocs)
└── website/       # Site institucional (Astro)
```

> Documentação completa: [`PRD_PLATAFORMA_IOT.md`](PRD_PLATAFORMA_IOT.md) · [`docs/`](docs/)

### Documentação por serviço

Cada serviço mantém o README ao lado do código (portas, variáveis, testes e
contratos):

- Plano de controle — `linx_core/services/`:
  [`identity_api`](linx_core/services/identity_api/README.md),
  [`control_api`](linx_core/services/control_api/README.md),
  [`docker_provisioner`](linx_core/services/docker_provisioner/README.md),
  [`jobs_worker`](linx_core/services/jobs_worker/README.md),
  [`jobs_status_worker`](linx_core/services/jobs_status_worker/README.md),
  [`notifications_api`](linx_core/services/notifications_api/README.md) e
  [`integration_edge`](linx_core/services/integration_edge/README.md).
- Middleware — [`routing`](middleware/services/routing/README.md).
- Ambiente do cliente — [`telemetry_consumer`](client/services/telemetry_consumer/README.md)
  e [`frontend`](client/frontend/README.md).
- Infraestrutura — [`infra/README.md`](infra/README.md),
  [`infra/kubernetes/README.md`](infra/kubernetes/README.md) e
  [`infra/terraform/README.md`](infra/terraform/README.md).
- Ferramentas e testes — [`scripts/README.md`](scripts/README.md) e
  [`tests/README.md`](tests/README.md).

## Contribuição

Instale as dependências da raiz (uma vez) para habilitar o hook de pre-commit:

```bash
npm install          # husky + lint-staged na raiz
pipx install ruff    # ou deixe `ruff` no PATH
```

O `.husky/pre-commit` roda `lint-staged` com a config do `package.json` da
raiz: arquivos do frontend passam por `prettier` + `oxlint`, e arquivos
Python por `ruff check --fix`. O hook cobre todo o monorepo (não só
`client/frontend`).
