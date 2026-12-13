# Design — Stack local de dev (sem Auth0) + telemetria per-app

Data: 2026-12-12
Status: aguardando aprovação

## 1. Intenção e porquê

Subir, com **um script**, todos os containers necessários para usar o produto
localmente pelo frontend: receber telemetria, cadastrar sensores/dispositivos,
gerenciar tenants/aplicações e criar credenciais de integração externa. O
frontend hoje é **Auth0-only** (`Login.tsx` só monta a URL do Auth0); o usuário
quer acessá-lo localmente **sem** Auth0/Cognito, mas contra o backend real.

Abordagem escolhida: **A — login local dev** contra o `identity_api`
(`POST /api/v1/auth/login`), que já existe. Telemetria: caminho **per-app**
(`telemetry_consumer` + TimescaleDB + REST/WS), não o caminho central (#367).

## 2. Objetivos

- Um comando sobe a stack completa de dev e derruba tudo (`up`/`down`/`logs`).
- Login local com usuário seedado (email/senha), sem Auth0, emitindo JWT real
  assinado pelo `identity_api` — aceito pelo `control_api` e pelo WebSocket.
- Pipeline de telemetria per-app funcional: MQTT → `routing` → RabbitMQ →
  `telemetry_consumer` → TimescaleDB.
- Frontend servido em container, acessível no navegador local.
- Cadastro de sensor/aplicação pela UI (via `control_api` → ChirpStack).
- Criação de credenciais de integração externa pela UI (`control_api`
  `/api/v1/api-credentials`; a API externa `integration_edge` fica opcional).

## 3. Não-objetivos

- Não implementar o caminho central de telemetria (`telemetry_edge`) nem
  `timescaledb-central` (fora do escopo per-app).
- Não substituir o Auth0 em produção; o login local é **dev-only**, atrás de
  flag de build.
- Não alterar o fluxo de deploy/K8s/CI.

## 4. Anti-objetivos

- Usar `VITE_AUTH_FAKE` + mocks (MSW): mocka o backend e não recebe telemetria
  real. Inaceitável para o objetivo.
- Expor segredos de produção ou gravar token em `localStorage`.

## 5. Restrições descobertas

- `VITE_AUTH_FAKE=true` exige `VITE_ENABLE_MOCKS=true` (`services/auth.ts:281`);
  mocks interceptam `/api/*` → sem backend real.
- Token vive só em memória (`services/api.ts`); não dá para injetar por fora sem
  tocar o app.
- Conflito de portas: `infra/docker-compose.base.yml` publica 5432/6379/8883 e
  `infra/docker-compose.yml` também sobe Postgres/Redis/Mosquitto. **Só um**
  Postgres/Redis/Mosquitto pode subir; da base subimos **apenas** `rabbitmq`.
- `linx_core/docker-compose.yml` já define `integration_edge`/`telemetry_edge`,
  que dependem de `timescaledb-central` (inexistente em compose). Por isso o
  `up` padrão sobe o core **sem** esses dois serviços.
- `telemetry_consumer` faz binding fixo em `linx.telemetry.{APP_ID}` /
  `application.{APP_ID}.#` (`config.py:102-119`). `APP_ID` de `client/.env`
  precisa ser igual ao `app_id` da aplicação criada na UI.
- REST `GET /api/v1/telemetry` exige `X-Service-Token` e o gateway não roteia
  `/api/v1/telemetry`. O dashboard usa historico por REST; **WS ao vivo**
  (`/ws/` no nginx do frontend → `telemetry_consumer`) funciona. Ver §9.
- Cadastro de tenant/aplicação/dispositivo via `control_api` chama o ChirpStack:
  precisa do ChirpStack no ar e `CHIRPSTACK_API_TOKEN` válido.

## 6. Abordagens consideradas (auth local)

- **A — Login local dev (escolhida):** flag `VITE_DEV_LOGIN=true` mostra form
  email/senha em `Login.tsx`; chama `POST /api/v1/auth/login` e
  `loginWithToken`. Backend real, token real. Custo: patch pequeno no frontend
  + seed de usuário.
- **B — Token dev injetado:** script assina JWT com `JWT_PRIVATE_KEY` e entrega
  via `?dev_token=` → `loginWithToken`. Também toca frontend, token expira,
  menos idiomático.
- **C — Fake auth + mocks:** zero código, mas sem backend/telemetria real.
  Rejeitada.

## 7. Design

### 7.1 Script `scripts/dev-stack.sh`

Subcomandos:

- `up` — sobe tudo na ordem, valida saúde, roda seed, imprime URLs/credenciais.
- `down` — derruba os projetos na ordem inversa (não remove volumes por padrão;
  `--volumes` remove).
- `logs [serviço]` — logs dos stacks de dev.
- `status` — `docker compose ps` de todos os projetos.
- `seed` — (re)executa o seed do admin.
- `bind-app <app_id>` — atualiza `APP_ID` em `client/.env` e recria
  `telemetry_consumer`.
- `simulate [dev_eui]` — publica um uplink de teste via `mosquitto_pub` (TLS) para
  `application/<APP_ID>/device/<dev_eui>/event/up`.

Projetos compose (isolados, mesma rede externa `linx-network`):
`linx-dev-infra`, `linx-dev-base`, `linx-dev-core`, `linx-dev-client`.

`up` executa, nesta ordem, com `set -euo pipefail` e `--wait`:

1. `bash scripts/bootstrap-network.sh`
2. `bash infra/scripts/gen-mosquitto-certs.sh` (idempotente)
3. validar arquivos `.env` e variáveis obrigatórias (§7.3)
4. `docker build -t linx-tenant-app:latest client/tenant_app`
5. infra: `docker compose --env-file infra/.env -f infra/docker-compose.yml up -d --wait`
   (chirpstack, gateway bridges, rest-api, postgres, redis, mosquitto + inits)
6. base: `docker compose --env-file infra/.env -f infra/docker-compose.base.yml up -d --wait rabbitmq`
7. core: `docker compose --env-file linx_core/.env -f linx_core/docker-compose.yml up -d --build --wait`
   (db, redis, identity_api, control_api, notifications_api, docker_provisioner,
   jobs_worker, jobs_status_worker, gateway)
8. client: `docker compose --env-file client/.env -f client/docker-compose.yml
   -f scripts/dev/stack.override.yml up -d --build --wait` (timescaledb,
   telemetry_consumer, frontend, routing — via override)
9. seed do admin (§7.4)
10. imprimir resumo: URL do frontend, credenciais, ChirpStack, comandos úteis.

### 7.2 `scripts/dev/stack.override.yml`

Override só de dev, sem tocar nos composes de aplicação:

- `routing` — build `middleware/services/routing/Dockerfile`; env MQTT
  (`MQTT_BROKER_HOST=mosquitto`, `MQTT_BROKER_PORT=8883`, TLS on, CA montada de
  `infra/configuration/mosquitto/certs/ca.crt`), `RABBIT_URL` (credenciais do
  rabbitmq da base), `MQTT_TOPIC=application/+/device/+/event/up`; rede
  `linx-network`; `depends_on: rabbitmq`.
- `frontend` — publica `8088:80` (dev; evita conflito com ChirpStack 8080 e
  REST 8090), sem depender de `frontend-tls`.

Para evitar conflitos, o `up` **não** inicia `postgres`/`redis`/`mosquitto` da
base, nem `frontend-tls`/`certbot`.

### 7.3 Config/env e sincronização

Pré-condição: existirem `infra/.env`, `linx_core/.env`,
`linx_core/identity_api.env`, `linx_core/control_api.env`, `client/.env`
(copiar dos `.example` só se ausentes; nunca sobrescrever).

O script valida/deriva (idempotente, com backup `.bak` quando alterar):

- `client/.env:RABBIT_URL` = `amqp://<RABBITMQ_ADMIN_USER>:<RABBITMQ_ADMIN_PASSWORD>@rabbitmq:5672/%2f`
  usando credenciais de `infra/.env`.
- `client/.env:JWT_PUBLIC_KEY` = pública derivada de
  `linx_core/identity_api.env:JWT_PRIVATE_KEY` (`openssl pkey -pubout`, uma
  linha com `\n` literais). Deve bater com `control_api.env:JWT_PUBLIC_KEY`.
- `client/.env:TELEMETRY_SERVICE_TOKEN` e `DB_PASSWORD`: valores dev fortes
  (não-placeholder; validadores rejeitam `changeme`).
- `linx_core/.env:CHIRPSTACK_API_TOKEN` presente (necessário para CRUD via UI).
- Avisar (não falhar) se `linx_core/.env:MOSQUITTO_ADMIN_HOST` estiver definido
  sem os segredos correspondentes.

### 7.4 Seed do admin (dev)

Novo `linx_core/scripts/seed_dev_admin.py`, executado dentro do container:

```
docker compose -p linx-dev-core --env-file linx_core/.env \
  -f linx_core/docker-compose.yml exec -T identity_api \
  python -m scripts.seed_dev_admin
```

- Idempotente: cria `User` se o email não existir; usa `hash_password` do
  `identity_api.security`.
- `is_admin=True`, `is_active=True`, `email_verified=True`.
- Defaults: `admin@linx.local` / `admin12345` (sobrescrevíveis por
  `DEV_ADMIN_EMAIL`/`DEV_ADMIN_PASSWORD`). Imprime as credenciais ao final.
- Admin global recebe `ADMIN_PERMISSIONS` (`security.py:132`), suficiente para
  criar tenant/aplicação/dispositivo na UI.

### 7.5 Mudança no frontend (login local dev)

- `client/frontend/src/services/auth.ts`: helper `devLoginEnabled()` →
  `import.meta.env.VITE_DEV_LOGIN === 'true'` (independente de mocks).
- `client/frontend/src/pages/Login.tsx`: quando `devLoginEnabled()`:
  - renderiza form email/senha (substitui o redirect Auth0);
  - `handleSubmit` → `login(email, password)` (já existe) → `loginWithToken` →
    `navigate('/tenants')`.
  - erros exibidos inline; sem redirect automático para Auth0.
- `client/frontend/Dockerfile`: `ARG VITE_DEV_LOGIN=false` + `ENV VITE_DEV_LOGIN`.
- `client/docker-compose.yml`: build arg
  `VITE_DEV_LOGIN: ${VITE_DEV_LOGIN:-false}`.
- `client/.env.example` e `.env`: `VITE_DEV_LOGIN=false` (script não ativa; o
  usuário sobe com `VITE_DEV_LOGIN=true` no ambiente do `up` ou no `.env`).
- Testes: ajustar/estender `Login.test.tsx` para o modo dev (fake timers não
  necessários); garantir que o modo Auth0 continua igual quando flag desligada.

### 7.6 Fluxo de uso

1. `VITE_DEV_LOGIN=true scripts/dev-stack.sh up`
2. Abrir `http://localhost:8088` → login `admin@linx.local` / `admin12345`.
3. Criar tenant e aplicação na UI (usa ChirpStack). Anotar o `app_id`.
4. `scripts/dev-stack.sh bind-app <app_id>` (sincroniza `APP_ID` e recria consumer).
5. Cadastrar dispositivo/sensor na UI.
6. `scripts/dev-stack.sh simulate <dev_eui>` → dados aparecem no TimescaleDB e no
   WS ao vivo do dashboard.
7. Criar credenciais de integração externa na UI (aba Integrações/API keys).

## 8. O que fica para o builder decidir/ajustar

- Nomes finais de flags/arquivos e mensagens do script.
- Estratégia de `--wait-timeout` e de health-check do `routing` (não expõe HTTP;
  usar log funcional ou aguardar pipeline via probe).
- Se `bind-app` deve também recriar `routing` (provável que não; routing é
  agnóstico de app_id).
- Reaproveitar `tests/integration/telemetry/conftest.py` como referência de envs
  e comandos de probe.

## 9. Limitações conhecidas (documentadas, fora do core)

- **Histórico REST do dashboard**: `/api/v1/telemetry` não é roteado pelo
  gateway e exige `X-Service-Token`; o browser não o envia. O WS ao vivo
  funciona. Correção possível (rota dedicada no gateway + injeção server-side do
  token, ou proxy específico no nginx do frontend) fica como follow-up.
- `integration_edge` (API externa headless) não sobe no `up` padrão por depender
  de `timescaledb-central`/`telemetry_edge` (escopo central). Criar credenciais
  pela UI não depende dele.
- `APP_ID` é fixo por instância do `telemetry_consumer`; trocar de aplicação
  exige `bind-app` + recriação do consumer.
