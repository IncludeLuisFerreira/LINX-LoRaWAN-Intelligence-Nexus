# Client Agent — API por tenant

Agente por tenant do LINX. É uma API HTTP mínima em FastAPI que expõe health
local e um endpoint de identidade protegido por JWT. **Não** valida
conectividade gRPC, não faz cache de configuração de tenant e não roteia
requisições de usuários: o roteamento do plano de controle continua no
`identity_api` (`linx_core/`).

A ingestão de telemetria **não** passa por REST neste serviço. Quem consome os
uplinks é o [`routing`](../routing/README.md) (MQTT → RabbitMQ); a persistência
é do [`telemetry_consumer`](../../../client/services/telemetry_consumer/README.md).

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Protocolo | HTTP/1.1 (Uvicorn) |
| Porta | `8001` (`EXPOSE 8001` no Dockerfile) |
| Autenticação | JWT RS256 em `/api/v1/agent/me`; `X-Service-Token` em `/health` |

## Endpoints

| Método | Rota | Autenticação | Descrição |
| ------ | ---- | ------------ | --------- |
| `GET` | `/health` | `X-Service-Token` | Health local (`{"status":"ok"}`). Sem header → `401`; `SERVICE_TOKEN` não configurado → `503` (fail-closed). |
| `GET` | `/api/v1/agent/me` | `Authorization: Bearer <JWT>` | Devolve as claims do access token validado. |

### `/api/v1/agent/me`

Valida o token localmente com a chave pública de `JWT_PUBLIC_KEY`:

- algoritmo `RS256`;
- claim `type` obrigatoriamente `access` (refresh token é rejeitado);
- expiração validada pela biblioteca `python-jose`.

Header ausente, esquema diferente de `Bearer`, token vazio, assinatura
inválida, algoritmo errado, token expirado ou chave não configurada → `401`.

### `/health`

Health **local** desde a issue #336: não chama `agent_bridge` nem outro
serviço externo. Com `SERVICE_TOKEN` válido responde sempre
`{"status":"ok"}`. O token é comparado em tempo constante e é distinto do JWT
de usuário. A configuração é carregada uma vez no lifespan e reutilizada por
request.

## Configuração

| Variável | Default | Descrição |
| -------- | ------- | --------- |
| `JWT_PUBLIC_KEY` | `""` | Chave pública RS256 do `identity_api` usada em `/api/v1/agent/me`. Aceita `\n` literal. Vazia → `401`. |
| `SERVICE_TOKEN` | `""` | Segredo de infraestrutura compartilhado, exigido em `X-Service-Token` no `/health`. Vazio → `503`. |

`AgentSettings` lê `.env` e ignora variáveis extras.

## Fluxo

```
cliente interno ──X-Service-Token──> GET /health
usuário/API     ──Bearer JWT───────> GET /api/v1/agent/me → claims
```

## Como rodar

```bash
cd middleware/services/client_agent
poetry install
cp .env.example .env
poetry run uvicorn agent.main:app --reload --port 8001
```

Verificação:

```bash
curl -H "X-Service-Token: <SERVICE_TOKEN>" http://localhost:8001/health
# {"status":"ok"}
```

## Como testar

```bash
poetry run pytest
poetry run task lint    # black + isort + mypy + flake8
```

Os testes cobrem `/health` (token correto, ausente, errado e fail-closed),
JWT (token válido, refresh rejeitado, expirado, chave errada, algoritmo errado,
chave via env) e defaults de configuração.

## Migração para `X-Service-Token` (#84)

Monitores e probes que chamam `/health` sem o header passam a receber `401`.

1. Configure `SERVICE_TOKEN` no agente e em quem chama `/health` (mesmo valor).
2. Redepoie os chamadores enviando `X-Service-Token`.
3. Só então retire a versão antiga do agente.

## Deprecação do `agent_bridge` (#336)

`SaasGrpcClient`, cache TTL, `GetAppConfig` e as variáveis `SAAS_GRPC_HOST`,
`GRPC_TIMEOUT_SECONDS`, `CONFIG_CACHE_TTL_SECONDS`,
`GRPC_CLIENT_CERT_PATH`, `GRPC_CLIENT_KEY_PATH` e `GRPC_CA_CERT_PATH` foram
removidos. `grpcio`/`protobuf` saíram das dependências diretas; ainda aparecem
no lock como transitivos de `linx-shared` (logging/auth).

> **Dependência de path:** `linx-shared` permanece porque
> `linx_shared.logging` e `linx_shared.auth` são usados pelo serviço; não são
> stubs gRPC. O contexto de build é a raiz do repositório.

## Docker

```bash
# a partir da raiz do repositório
docker build -f middleware/services/client_agent/Dockerfile -t client-agent-api .
docker run --rm -p 8001:8001 \
  -e SERVICE_TOKEN=<token> -e JWT_PUBLIC_KEY=<pem> client-agent-api
```

## Estrutura

| Arquivo | Responsabilidade |
| ------- | ---------------- |
| `src/agent/main.py` | App FastAPI, lifespan e rotas `/health` e `/api/v1/agent/me`. |
| `src/agent/config.py` | `AgentSettings` (`JWT_PUBLIC_KEY`, `SERVICE_TOKEN`). |
| `src/agent/auth.py` | Dependency `get_current_user` (JWT RS256, `type=access`). |
| `src/agent/service_token.py` | Dependency `verify_service_token` (`X-Service-Token`). |
| `tests/` | Health, JWT, tipo de token e configuração. |
| `Dockerfile` | Imagem multi-stage com Uvicorn na porta 8001. |
