# O .PHONY avisa ao Make que essas palavras são nomes de comandos, e não nomes de arquivos físicos na pasta.
.PHONY: help up down logs build stop-all progress integration test-integration \
	up-infra down-infra logs-infra \
	up-base down-base logs-base \
	up-core down-core logs-core \
	up-client down-client logs-client \
	build-tenant-image \
	dev-up dev-down dev-down-volumes dev-status dev-logs dev-seed \
	dev-smoke dev-simulate dev-bind-app

# Composes do repositório. O `up`/`down`/`logs`/`build` sem sufixo operam a
# stack de infraestrutura (retrocompatível com o quickstart do README).
INFRA         := infra/docker-compose.yml
INFRA_BASE    := infra/docker-compose.base.yml
CORE          := linx_core/docker-compose.yml
CLIENT        := client/docker-compose.yml
DEV_STACK     := scripts/dev-stack.sh

help:
	@echo "Targets por stack do monorepo:"
	@echo "  up-infra        $(INFRA)"
	@echo "  up-base         $(INFRA_BASE)"
	@echo "  up-core         $(CORE)"
	@echo "  up-client       $(CLIENT)"
	@echo "  build-tenant-image  imagem mínima linx-tenant-app:latest"
	@echo "  test-integration  tests/integration/run.sh"
	@echo "Cada stack tem também down-<stack> e logs-<stack>."
	@echo ""
	@echo "Ambiente local completo (dev, um comando):"
	@echo "  dev-up              sobe tudo (infra+rabbitmq+core+client), sincroniza"
	@echo "                      .env de dev, valida portas e seeda o admin"
	@echo "  dev-down            derruba o ambiente (preserva volumes)"
	@echo "  dev-down-volumes    derruba e apaga os volumes (recria banco do zero)"
	@echo "  dev-status          ps de cada stack"
	@echo "  dev-logs [SERVICE=x]  logs; sem SERVICE segue todos os stacks"
	@echo "  dev-seed            (re)cria o admin de dev (admin@linx.dev)"
	@echo "  dev-bind-app APP_ID=x  sincroniza APP_ID e recria telemetry_consumer"
	@echo "  dev-simulate [DEV_EUI=x] [APP_ID=y]  publica um uplink MQTT de teste"
	@echo "  dev-smoke           health + login local + simulação de telemetria"
	@echo ""
	@echo "Detalhes/limitações: scripts/dev-stack.sh help"

# --- Infraestrutura base (ChirpStack v4 + MQTT + PostgreSQL) ---
# `up`/`build`/`down`/`logs` mantêm o comportamento histórico (stack `infra/`).
up: stop-all
	bash scripts/bootstrap-network.sh
	docker compose -f $(INFRA) up -d

build:
	bash scripts/bootstrap-network.sh
	docker compose -f $(INFRA) up -d --build

down:
	docker compose -f $(INFRA) down

logs:
	docker compose -f $(INFRA) logs -f

up-infra:
	bash scripts/bootstrap-network.sh
	docker compose -f $(INFRA) up -d
down-infra:
	docker compose -f $(INFRA) down
logs-infra:
	docker compose -f $(INFRA) logs -f

# --- Base de dev (PostgreSQL 15 + Redis 7 + Mosquitto) ---
up-base:
	bash scripts/bootstrap-network.sh "$${LINX_NETWORK:-linx-network}"
	docker compose -f $(INFRA_BASE) up -d
down-base:
	docker compose -f $(INFRA_BASE) down
logs-base:
	docker compose -f $(INFRA_BASE) logs -f

# --- Imagem mínima provisionada por aplicação (issue #58) ---
build-tenant-image:
	docker build -t linx-tenant-app:latest client/tenant_app

# --- Plano de controle (linx_core: identity_api + control_api + db) ---
up-core:
	docker compose -f $(CORE) up -d
down-core:
	docker compose -f $(CORE) down
logs-core:
	docker compose -f $(CORE) logs -f

# --- Ambiente isolado do cliente (frontend + telemetry_consumer + TimescaleDB) ---
up-client:
	docker compose -f $(CLIENT) up -d
down-client:
	docker compose -f $(CLIENT) down
logs-client:
	docker compose -f $(CLIENT) logs -f

# COMANDO PARA PARAR TUDO (IGNORA SE NÃO HOUVER CONTAINERS RODANDO)
stop-all:
	docker ps -q | xargs -r docker stop

# Atualiza o PROGRESS.MD com o estado atual das issues.
progress:
	python3 scripts/update_progress.py

# Testes de integração ponta-a-ponta (sobe a stack de tests/integration,
# roda o pytest e derruba tudo no fim).
integration test-integration:
	tests/integration/run.sh

# --- Ambiente local completo de dev (SaaS de ponta a ponta) ---
# Orquestra os quatro composes (infra, rabbitmq da base, core e client) na rede
# linx-network, sincroniza os .env de dev e habilita o login local. Ver o
# cabeçalho de scripts/dev-stack.sh para limitações conhecidas.
dev-up:
	$(DEV_STACK) up

dev-down:
	$(DEV_STACK) down

dev-down-volumes:
	$(DEV_STACK) down --volumes

dev-status:
	$(DEV_STACK) status

dev-logs:
	$(DEV_STACK) logs $(SERVICE)

dev-seed:
	$(DEV_STACK) seed

dev-smoke:
	$(DEV_STACK) smoke

dev-simulate:
	$(DEV_STACK) simulate $(DEV_EUI) $(APP_ID)

dev-bind-app:
	@[ -n "$(APP_ID)" ] || { echo "uso: make dev-bind-app APP_ID=<app_id>"; exit 1; }
	$(DEV_STACK) bind-app "$(APP_ID)"
