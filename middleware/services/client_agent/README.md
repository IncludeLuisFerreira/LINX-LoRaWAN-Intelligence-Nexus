# Client Agent

Agente por tenant do LINX — valida a conectividade gRPC com o Linx Core no
startup e resolve a configuração de cada tenant sob demanda via
`GetAppConfig(app_id)`, com cache TTL. O endpoint protegido
`/api/v1/agent/me` valida JWT RS256 emitido pelo `identity_api` usando a
chave pública de `JWT_PUBLIC_KEY`. O roteamento de requisições de usuários
continua no `identity_api` (`linx_core/`); `/health` exige o token de serviço
compartilhado (`X-Service-Token`, #84), distinto do JWT de usuário.

> A ingestão de telemetria é feita pelo serviço **routing**
> (`middleware/services/routing`): ele consome os uplinks do ChirpStack via MQTT e
> publica envelopes normalizados no exchange RabbitMQ `linx.telemetry`, consumidos e
> persistidos pelo `telemetry_consumer` (`client/services/telemetry_consumer`). Este
> serviço (`client_agent`) fica com o cliente gRPC (`GetAppConfig`) e `/health`.

## 📋 O que foi feito

- [x] Scaffold do serviço com **FastAPI** (`0.141.x`) + **Uvicorn** (`0.52.x`).
- [x] Estrutura `src/agent/` com `main.py` (`app = FastAPI()`) e `GET /health`.
- [x] Teste de smoke (`tests/test_main.py`) validando `/health`.
- [x] Tooling de dev espelhado do `linx_core`: `black`, `isort`, `flake8`,
      `mypy`, `pytest` + `pytest-cov`, `taskipy` e `httpx`.
- [x] `Dockerfile` mínimo (`python:3.12-slim` + poetry + uvicorn).
- [x] Stubs gRPC do contrato `linx_agent.proto` consumidos do pacote compartilhado `linx_shared`.

## 📍 Endpoints

| Método | Rota      | Descrição                                                        |
| :----: | --------- | ---------------------------------------------------------------- |
| `GET`  | `/health` | Health check: `{"status":"ok","saas_grpc":true}` (503 e `degraded` quando o SaaS está inacessível). Exige `X-Service-Token`; sem header retorna `401`. |
| `GET`  | `/api/v1/agent/me` | Endpoint protegido por JWT: devolve as claims do token. Sem token/inválido retorna `401`. |

> A ingestão de telemetria **não** passa por REST: o `client_agent` deixa de expor
> `POST /ingest`. Ele fica com o cliente gRPC (`GetAppConfig`), `GET /health` e
> `GET /api/v1/agent/me`. A ingestão é feita pelo `routing` (MQTT → RabbitMQ) e
> persistida pelo `telemetry_consumer`.

### 🔐 Migração para `X-Service-Token` (#84)

Ao atualizar um ambiente existente, **siga a ordem abaixo**. Monitores e probes
que chamam `/health` sem o header passam a receber `401`; se `SERVICE_TOKEN` não
estiver configurado no agente, o endpoint responde `503` (fail-closed).

1. **Configure `SERVICE_TOKEN`** no ambiente do `client_agent` e nos componentes
   internos que consultam `/health`, usando o mesmo segredo compartilhado com o
   SaaS.
2. **Atualize monitores e probes** para enviar
   `X-Service-Token: <SERVICE_TOKEN>`. Contra a versão antiga do agente o header
   extra é ignorado, então essa etapa não quebra o monitoramento.
3. **Faça o deploy** do `client_agent` com o guard habilitado.

Não inverta a ordem: deploy antes de atualizar o monitor derruba o health check
(`401`), e deploy sem `SERVICE_TOKEN` configurado deixa o endpoint em `503`.

## 🌐 Fluxo ponta-a-ponta com `curl`

O fluxo abaixo demonstra **criar um tenant** no SaaS REST e verificar a
conectividade gRPC do middleware. Os comandos valem para local e AWS — troque
apenas o host.

### Pré-requisitos e portas

| Serviço        | Porta   | Papel no fluxo                                           |
| -------------- | ------- | -------------------------------------------------------- |
| `identity_api` | `8000`  | SaaS REST — cria o tenant.                               |
| `client_agent` | `8001`  | Middleware — gRPC (`GetAppConfig`) e `/health`.          |
| `agent_bridge` | `50051` | gRPC do SaaS — configuração do tenant (`GetAppConfig`).  |

Suba a stack e confirme que os serviços estão de pé:

```bash
cd deploy
docker compose up -d --build
docker compose ps          # identity_api, client_agent e agent_bridge "Up"
```

### 1. Criar um tenant no SaaS (`identity_api`)

```bash
curl -i -X POST http://<saas>:8000/api/v1/tenant/ \
  -H 'Content-Type: application/json' \
  -d '{"name": "ACME"}'
```

Resposta esperada (`201 Created`), com o `id` em UUID v4 e o header `Location`
apontando para o recurso:

```http
HTTP/1.1 201 Created
location: http://<saas>:8000/api/v1/tenant/3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44
content-type: application/json

{
  "name": "ACME",
  "description": "",
  "id": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
  "created_at": "2026-09-26T12:00:00Z",
  "updated_at": "2026-09-26T12:00:00Z"
}
```

> O `POST` exige a **barra final** (`/api/v1/tenant/`). Sem ela o FastAPI responde
> `307 Temporary Redirect`.

### 2. Conferir a conectividade gRPC do Client Agent

```bash
# Sem X-Service-Token: 401
curl -i http://<agent>:8001/health

# Com o token de serviço compartilhado com o SaaS: 200
curl -i http://<agent>:8001/health \
  -H "X-Service-Token: <SERVICE_TOKEN>"
# esperado: 200 {"status":"ok","saas_grpc":true}
```

### 3. Validar o endpoint protegido por JWT

```bash
# Sem token: 401
curl -i http://<agent>:8001/api/v1/agent/me

# Com token válido (RS256, assinado pelo SaaS): 200 + claims
curl -i http://<agent>:8001/api/v1/agent/me \
  -H "Authorization: Bearer <access_token>"
```

> O token é o `access_token` emitido pelo `identity_api`. A chave pública
> RS256 correspondente deve estar em `JWT_PUBLIC_KEY` no ambiente do agente.
> Ela precisa ser do mesmo par que o `JWT_PRIVATE_KEY` do `identity_api`
> (issue #74), gerado por ambiente. Ao trocar o par, faça rollout coordenado
> dos dois serviços; tokens antigos deixam de ser aceitos.

### Reproduzindo na AWS

Os comandos são os mesmos; mude apenas o host:

- `<saas>` e `<agent>` → IP público ou DNS das instâncias EC2 (podem ser a mesma
  máquina, com portas distintas).
- **Security Group (inbound):** libere `8000` (REST) e `8001` (`/health`) apenas
  para IPs internos do SaaS; `/health` exige `X-Service-Token` e não é um probe
  público. A porta `50051` (gRPC) **não** deve ir para `0.0.0.0/0` — restrinja
  ao IP do Client Agent.
- Com a borda TLS em nginx (#181), use `https://<dominio>` no lugar de
  `http://<saas>`; o encaminhamento interno para o backend permanece em HTTP.

### Erros comuns

| Resposta                   | Causa provável                                                            |
| -------------------------- | ------------------------------------------------------------------------- |
| `307` em `/api/v1/tenant`  | Falta a barra final (`/api/v1/tenant/`).                                 |
| `422 Unprocessable Entity` | Payload fora do schema (`name` ausente, tipos errados).                  |
| `401 Unauthorized`         | `X-Service-Token` ausente/inválido em `/health` (#84).                   |
| `503 Service Unavailable`  | gRPC do SaaS inacessível (`saas_grpc: false`) ou `SERVICE_TOKEN` não configurado. |
| `404 Not Found`            | `tenant_id`/`app_id` inexistente em rotas com `{id}`.                    |

> Visão completa da topologia, contrato gRPC e variáveis de ambiente:
> [Comunicação entre Serviços](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/docs/comunicacao_entre_servicos.md).

## 📁 Estrutura

| Arquivo                       | Responsabilidade                                |
| ----------------------------- | ----------------------------------------------- |
| `pyproject.toml`              | Dependências, pacote `agent` e tasks de dev.    |
| `poetry.lock`                 | Versões travadas das dependências.              |
| `src/agent/main.py`           | Aplicação FastAPI, lifespan gRPC e `/health` (protegido por token de serviço). |
| `src/agent/config.py`         | `AgentSettings` (host gRPC, timeout, TTL do cache, chave pública JWT e `SERVICE_TOKEN`) via env. |
| `src/agent/auth.py`           | Dependency `get_current_user`: valida `Authorization: Bearer` (RS256) contra `JWT_PUBLIC_KEY`. |
| `src/agent/service_token.py`  | Dependency `verify_service_token`: valida `X-Service-Token` em `/health` (#84). |
| `src/agent/grpc_client.py`    | `SaasGrpcClient` (`GetAppConfig` + cache TTL + conectividade). |
| `linx_shared.grpc`            | Stubs gRPC do contrato `linx_agent.proto` (pacote compartilhado). |
| `tests/test_main.py`          | Testes do `/health` e do lifespan com `TestClient`. |
| `tests/test_auth.py`          | Testes do JWT: token válido, 401 e chave via env. |
| `tests/test_config.py`        | Testes dos defaults de `AgentSettings`.         |
| `tests/test_grpc_client.py`   | Testes do `SaasGrpcClient` (mapeamento, cache, erros). |
| `Dockerfile`                  | Imagem mínima para rodar o serviço (porta 8001). |

## ⚙️ Instalação

```bash
poetry install
```

## ▶️ Executando

```bash
cp .env.example .env
poetry run uvicorn agent.main:app --reload --port 8001
```

Verificação:

```bash
curl -H "X-Service-Token: <SERVICE_TOKEN>" http://localhost:8001/health
# {"status":"ok","saas_grpc":true}
```

## 🔗 Middleware — conexão gRPC com o Linx Core

No startup o middleware abre um canal gRPC com o Linx Core e valida a
conectividade (sem derrubar o serviço em caso de falha). A configuração de
cada tenant é resolvida sob demanda com `GetAppConfig(app_id)` e cacheada.
Configuração por variáveis de ambiente:

| Variável                   | Default         | Descrição                                      |
| -------------------------- | --------------- | ---------------------------------------------- |
| `SAAS_GRPC_HOST`           | `agent_bridge:50051` | Endereço `host:porta` do gRPC do Linx Core. |
| `GRPC_TIMEOUT_SECONDS`     | `5`             | Timeout (s) das chamadas/checagem gRPC.        |
| `CONFIG_CACHE_TTL_SECONDS` | `60`            | TTL (s) do cache de `GetAppConfig` por `app_id`. |
| `GRPC_RETRY_MAX_ATTEMPTS`  | `3`             | Tentativas totais de `GetAppConfig` para códigos transitórios. |
| `GRPC_RETRY_BASE_DELAY_SECONDS` | `0.5`      | Delay base (s) do backoff exponencial com jitter. |
| `GRPC_RETRY_MAX_DELAY_SECONDS`  | `8`        | Teto (s) do delay entre tentativas.            |
| `GRPC_CIRCUIT_BREAKER_FAILURE_THRESHOLD` | `5` | Falhas transitórias consecutivas para abrir o circuito. |
| `GRPC_CIRCUIT_BREAKER_RECOVERY_SECONDS`  | `30` | Tempo (s) em OPEN antes de liberar uma tentativa HALF_OPEN. |
| `JWT_PUBLIC_KEY`           | `""`            | Chave pública RS256 do SaaS usada em `/api/v1/agent/me`. Deve corresponder ao `JWT_PRIVATE_KEY` do `identity_api`. Use `\n` para quebras de linha. |
| `SERVICE_TOKEN`            | `""`            | Segredo de infraestrutura compartilhado com o SaaS, exigido no header `X-Service-Token` de `/health` (#84). Distinto do JWT de usuário; sem ele o health falha fechado com `503`. |

> `SAAS_GRPC_HOST` precisa apontar para um endereço alcançável de dentro do
> container do middleware. `localhost:50051` só funciona em dev na mesma máquina;
> em container use o IP privado/DNS do SaaS ou um alias de rede Docker.

### Retry e circuit breaker (#339)

`GetAppConfig` é retentado com backoff exponencial e jitter apenas nos códigos
transitórios (`UNAVAILABLE`, `DEADLINE_EXCEEDED`, `RESOURCE_EXHAUSTED`,
`ABORTED`). `UNAUTHENTICATED`, `PERMISSION_DENIED`, `INVALID_ARGUMENT` e
`NOT_FOUND` falham na primeira tentativa, pois retentar não resolve.

Após `GRPC_CIRCUIT_BREAKER_FAILURE_THRESHOLD` falhas transitórias consecutivas,
o circuito abre e as chamadas falham rápido com `CircuitBreakerOpenError`, sem
tocar a rede. Depois de `GRPC_CIRCUIT_BREAKER_RECOVERY_SECONDS`, o estado vira
HALF_OPEN e uma única chamada de teste é permitida: sucesso fecha o circuito;
falha abre novamente. As transições são logadas com estado anterior/novo.
`check_connectivity()` continua independente do circuito e nunca derruba o app;
`/health` segue reportando `degraded` enquanto o Linx Core estiver inacessível.

> O `/health` exige `X-Service-Token` (#84) e revalida a conectividade com um
> cache curto (5 s), retornando `503`/`degraded` enquanto o SaaS estiver
> inacessível. Por isso não deve ser usado como probe de liveness — apenas como
> readiness de dependência, chamado por componentes internos do SaaS.

## 🧪 Testes

```bash
poetry run pytest
```

## 🔌 Contrato gRPC (stubs)

O contrato `AgentBridge` é definido em `proto/linx_agent.proto` (raiz do repo).
Os stubs Python são versionados em `linx_core/shared/src/linx_shared/grpc/` e
consumidos via path dependency (sem cópia local, #215). Para verificar e
regenerar:

```bash
poetry run python -c "from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc"
bash ../../../scripts/gen_proto.sh
```

## 🛠️ Lint e tipos

```bash
task lint          # black + isort + mypy + flake8
```

## 🐳 Docker

O `Dockerfile` usa a raiz do repositório como contexto de build (precisa de
`linx_core/shared` para a path dependency). A partir da raiz:

```bash
docker build -f middleware/services/client_agent/Dockerfile -t client-agent-api .
docker run --rm -p 8001:8001 --env-file middleware/services/client_agent/.env client-agent-api
```

Em produção use o compose unificado `deploy/docker-compose.yml` (serviço
`client_agent`), com o `SAAS_GRPC_HOST` apontando para o endereço acessível do
Linx Core.

### mTLS no canal gRPC (#82)

O cliente apresenta certificado ao `agent_bridge` e valida o servidor pela CA:

```bash
bash scripts/gen-grpc-certs.sh
# Gera certs/grpc/{ca,server,client}. O .env.example aponta para esses caminhos.
SAAS_GRPC_HOST=agent_bridge:50051
GRPC_CA_CERT_PATH=../../../certs/grpc/ca/ca.crt
GRPC_CLIENT_CERT_PATH=../../../certs/grpc/client/client.crt
GRPC_CLIENT_KEY_PATH=../../../certs/grpc/client/client.key
```

Os três caminhos devem ser configurados juntos. Com nenhum deles o canal cai
para `insecure_channel` (apenas dev); com apenas parte deles o startup falha.
O log do `agent_bridge` registra `Handshake mTLS confirmado: peer=linx-client-agent`
a cada chamada autenticada.
