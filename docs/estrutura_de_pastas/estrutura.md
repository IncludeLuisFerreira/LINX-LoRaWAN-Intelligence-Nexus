# Estrutura de Pastas - Projeto LINX (Cloud)

Este documento resume a estrutura de primeiro nível do repositório do projeto
LINX e o objetivo de cada diretório.

| Diretório / Pasta | Objetivo Principal |
| :--- | :--- |
| **`linx_core/`** | Plano de controle (Core) da plataforma. Microsserviços `services/identity_api/` (REST FastAPI, **auth-only**: autenticação, RBAC, usuários, convites e criptografia de credenciais — sem CRUD de domínio), `services/control_api/` (REST+gRPC do plano de controle: regras, alertas, device profiles, devices, applications, jobs e `ReportViolation`; **novos domínios nascem aqui**) e `services/docker_provisioner/` (gRPC DockerProvisioner, único com acesso ao socket Docker), além da biblioteca comum `shared/` (`linx_shared`, incluindo os stubs gRPC dos contratos). Integra com ChirpStack/MQTT e orquestra o provisionamento dos tenants. |
| **`middleware/`** | Camada de middleware. `services/routing/` roteia os uplinks MQTT do ChirpStack para a exchange RabbitMQ do tenant. `services/client_agent/` é o agente por tenant (endpoint `/health` **local**, sem cliente gRPC — o `agent_bridge` foi deprecado na #336). O `client_agent` **não** valida JWT nem faz roteamento de requisições — essa responsabilidade é do `identity_api` (`linx_core/`). |
| **`client/`** | Ambiente isolado do cliente. Contém o dashboard web (`frontend/`), o consumidor de telemetria (`services/telemetry_consumer/`), a imagem mínima provisionada por aplicação (`tenant_app/`) e a estrutura do banco de dados (`db/`, TimescaleDB). Quando uma nova aplicação é criada, este diretório dita como o contêiner daquele cliente deve ser construído na nuvem. |
| **`client/frontend/`** | Aplicação web (Dashboard/Interface) do cliente. Renderiza os painéis consumindo o plano de controle via REST (`/api`) e a telemetria via REST/WebSocket, dependendo da aplicação acessada. O `/api` usa access JWT; o `/ws` usa ticket efêmero `type=ws`; o nginx não injeta token de serviço. |
| **`client/services/telemetry_consumer/`** | Serviço por tenant: consome a fila `linx.telemetry.{app_id}` (AMQP) e grava no TimescaleDB; expõe histórico (`GET /telemetry`, token de telemetria) e stream (`WS /ws/telemetry/{app_id}`, ticket `type=ws`). |
| **`infra/`** | Orquestração da **infraestrutura base** compartilhada. Contém a stack Docker Compose (ChirpStack, broker MQTT, PostgreSQL), o stack base de dev (`docker-compose.base.yml`, com Redis e RabbitMQ), os manifests Kubernetes em `kubernetes/` (base Kustomize + overlays `dockerhub`/`ecr`) e o módulo Terraform do cluster K3s em `terraform/`. |
| **`proto/`** | Contratos gRPC compartilhados (`linx_agent.proto`/`AgentBridge` e `linx_docker_provisioner.proto`/`DockerProvisioner`). Fonte única para geração dos stubs em `linx_core/shared`. |
| **`scripts/`** | Utilitários de operação: rede compartilhada (`bootstrap-network.sh`), geração de stubs gRPC (`gen_proto.sh`), atualização de progresso (`update_progress.py`), instalação de Docker (`docker_install.sh`) e checagens estáticas (`check_messaging_topology.py`). |
| **`tests/`** | Testes de integração ponta-a-ponta (`tests/integration/`). A suíte de telemetria monta os serviços reais em `tests/integration/telemetry/docker-compose.stack.yml`, com broker do stack base e rede isolada. |
| **`docs/`** | Documentação do projeto (MkDocs Material), publicada como site. |
| **`website/`** | Site institucional (Astro). |
| **`.github/`** | Workflows de CI/CD (`backend-ci`, `frontend-ci`, `middleware-ci`, `telemetry-consumer-ci`, `integration-ci`, `docs-ci`, `website-ci`). |
