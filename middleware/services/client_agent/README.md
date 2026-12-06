# Client Agent

Agente por tenant do LINX. O `/health` é **local** (#336): não há mais
cliente gRPC contra o `agent_bridge` (depreciado). O endpoint protegido
`/api/v1/agent/me` valida JWT RS256 emitido pelo `identity_api` usando a
chave pública de `JWT_PUBLIC_KEY`. O roteamento de requisições de usuários
continua no `identity_api` (`linx_core/`); `/health` exige o token de serviço
compartilhado (`X-Service-Token`, #84), distinto do JWT de usuário.

> A ingestão de telemetria é feita pelo serviço **routing**
> (`middleware/services/routing`): ele consome os uplinks do ChirpStack via MQTT e
> publica envelopes normalizados no exchange RabbitMQ `linx.telemetry`, consumidos e
> persistidos pelo `telemetry_consumer` (`client/services/telemetry_consumer`).

## 📋 O que foi feito

- [x] Scaffold do serviço com **FastAPI** (`0.141.x`) + **Uvicorn** (`0.52.x`).
- [x] Estrutura `src/agent/` com `main.py` (`app = FastAPI()`) e `GET /health`.
- [x] Teste de smoke (`tests/test_main.py`) validando `/health`.
- [x] Tooling de dev espelhado do `linx_core`: `black`, `isort`, `flake8`,
      `mypy`, `pytest` + `pytest-cov`, `taskipy` e `httpx`.
- [x] `Dockerfile` mínimo (`python:3.12-slim` + poetry + uvicorn).
- [x] `/health` local (#336): cliente gRPC `SaasGrpcClient`, cache TTL e
      variáveis `SAAS_GRPC_HOST`/`GRPC_*` removidos.

## 📍 Endpoints

| Método | Rota      | Descrição                                                        |
| :----: | --------- | ---------------------------------------------------------------- |
| `GET`  | `/health` | Health check local: `{"status":"ok"}`. Exige `X-Service-Token`; sem header retorna `401`. |
| `GET`  | `/api/v1/agent/me` | Endpoint protegido por JWT: devolve as claims do token. Sem token/inválido retorna `401`. |

> A ingestão de telemetria **não** passa por REST: o `client_agent` não expõe
> `POST /ingest`. A ingestão é feita pelo `routing` (MQTT → RabbitMQ) e
> persistida pelo `telemetry_consumer`.

### 🔐 Migração para `X-Service-Token` (#84)

Ao atualizar um ambiente existente, **siga a ordem abaixo**. Monitores e probes
que chamam `/health` sem o header passam a receber `401`; se `SERVICE_TOKEN` não
estiver configurado no agente, o endpoint responde `503` (fail-closed).

1. **Configure `SERVICE_TOKEN`** no ambiente do `client_agent` e nos componentes
   que chamam `/health`; ele precisa ser o mesmo valor compartilhado.
2. **Redeploie os componentes** que chamam `/health` passando o header
   `X-Service-Token`.
3. Só então **retire a versão antiga** do agente (que aceitava chamadas sem o
   header).

### Deprecação do `agent_bridge` (#336)

`GET /health` deixa de checar conectividade gRPC com o `agent_bridge`:
- a resposta é sempre `{"status":"ok"}` com `X-Service-Token` válido;
- `503` só acontece quando `SERVICE_TOKEN` não está configurado (fail-closed);
- `SaasGrpcClient`, cache TTL, `GetAppConfig` e as variáveis
  `SAAS_GRPC_HOST`, `GRPC_TIMEOUT_SECONDS`, `CONFIG_CACHE_TTL_SECONDS` e
  `GRPC_CLIENT_CERT_PATH`/`GRPC_CLIENT_KEY_PATH`/`GRPC_CA_CERT_PATH` foram
  removidos. `grpcio`/`protobuf` também saíram das dependências diretas; ainda
  aparecem no lock como transitivos do `linx-shared` (logging/auth).

## 📁 Estrutura

| Arquivo                       | Responsabilidade                                |
| ----------------------------- | ----------------------------------------------- |
| `pyproject.toml`              | Dependências, pacote `agent` e tasks de dev.    |
| `poetry.lock`                 | Versões travadas das dependências.              |
| `src/agent/main.py`           | Aplicação FastAPI, `/health` e `/api/v1/agent/me`. |
| `src/agent/config.py`         | `AgentSettings` (`JWT_PUBLIC_KEY` e `SERVICE_TOKEN`) via env. |
| `src/agent/auth.py`           | Dependency `get_current_user`: valida `Authorization: Bearer` (RS256) contra `JWT_PUBLIC_KEY`. |
| `src/agent/service_token.py`  | Dependency `verify_service_token`: valida `X-Service-Token` em `/health` (#84). |
| `tests/test_main.py`          | Testes do `/health` com `TestClient`.           |
| `tests/test_auth.py`          | Testes do JWT: token válido, 401 e chave via env. |
| `tests/test_config.py`        | Testes dos defaults de `AgentSettings`.         |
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
# {"status":"ok"}
```

## ⚙️ Variáveis de ambiente

| Variável         | Default | Descrição                                      |
| ---------------- | ------- | ---------------------------------------------- |
| `JWT_PUBLIC_KEY` | `""`    | Chave pública RS256 do SaaS usada em `/api/v1/agent/me`. Deve corresponder ao `JWT_PRIVATE_KEY` do `identity_api`. Use `\n` para quebras de linha. |
| `SERVICE_TOKEN`  | `""`    | Segredo de infraestrutura compartilhado com o SaaS, exigido no header `X-Service-Token` de `/health` (#84). Distinto do JWT de usuário; sem ele o health falha fechado com `503`. |

## 🧪 Testes

```bash
poetry run pytest
```

## 🛠️ Lint e tipos

```bash
task lint          # black + isort + mypy + flake8
```

## 🐳 Docker

> **Desvio da spec #336 §5:** a dependência `linx-shared` (path) permanece —
> `linx_shared.logging` e `linx_shared.auth` são usados pelo serviço; não são
> stubs gRPC. A imagem do tenant carrega as dependências transitivas dela.

O `Dockerfile` usa a raiz do repositório como contexto de build (precisa de
`linx_core/shared` para a path dependency). A partir da raiz:

```bash
docker build -f middleware/services/client_agent/Dockerfile -t client-agent-api .
docker run --rm -p 8001:8001 --env-file middleware/services/client_agent/.env client-agent-api
```

Em produção use o compose unificado `linx_core/docker-compose.yml` (serviço
`client_agent`).
