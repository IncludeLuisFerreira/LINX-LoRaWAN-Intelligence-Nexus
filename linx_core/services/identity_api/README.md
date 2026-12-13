# identity_api

Microserviço REST de **identidade** do LINX. Emite e valida os JWT da
plataforma, autentica usuários, gerencia o catálogo de usuários e emite
convites de tenant. É a única fonte das chaves de assinatura RS256 usadas pelos
demais serviços.

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Framework | FastAPI + Uvicorn |
| Porta interna | `8000` |
| Porta publicada no host (Compose) | `127.0.0.1:8001:8000` |
| Documentação | `/docs`, `/redoc`, `/openapi.json` apenas fora de `production` |

## Responsabilidades

- Login por e-mail/senha (Argon2) e emissão de access/refresh JWT RS256.
- Rotação de sessão via refresh token em cookie `httpOnly` (`refresh_token`).
- Revogação de refresh token no Redis e logout idempotente.
- Emissão de *stream/ws ticket* efêmero para o browser.
- Troca de identidade federada: Auth0 (SPA do cliente) e Cognito (site).
- CRUD de usuários (admin-only).
- Convite de usuário para um tenant (token no Redis, TTL 48 h).

## Endpoints

### Autenticação local — `/api/v1/auth`

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/login` | `{email, password}` → `access_token` + `expires_in`; grava o refresh no cookie. |
| `POST` | `/token` | OAuth2 password form; exige `X-Requested-With: XMLHttpRequest` (anti-CSRF). |
| `POST` | `/refresh` | Usa o cookie `refresh_token`; exige anti-CSRF; rejeita token revogado. |
| `POST` | `/logout` | Revoga o refresh no Redis e apaga o cookie; `204`. |
| `POST` | `/ws-ticket` | Emite ticket efêmero (`{ticket, expires_in}`) para WebSocket de telemetria. |

`POST /login` e `POST /token` compartilham o limite `RATE_LIMIT_LOGIN`
(padrão `10/minute` por IP). O refresh falha de forma *fail-open* se o Redis
estiver indisponível (o cookie continua sendo o controle primário).

### Auth0 (SPA) — `/api/v1/auth`

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/auth0/exchange` | Troca o `code` + PKCE por um access JWT da plataforma. |

Desabilitado (HTTP 503) quando `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID` ou
`AUTH0_AUDIENCE` não estão configurados. A audience é obrigatória para o Auth0
emitir access token JWT.

### Cognito (site/plataforma) — `/api/auth` e `/api/v1/auth`

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET`  | `/api/auth/login` | Redireciona para a Hosted UI; `signup`, `mode`, `redirect_to`. |
| `GET`  | `/api/auth/callback` | Recebe `code`/`state`, resolve/provisiona o usuário e cria sessão. |
| `GET`  | `/api/auth/me` | Identidade da sessão Cognito. |
| `POST` | `/api/auth/logout` | Encerra a sessão e redireciona ao site. |
| `POST` | `/api/v1/auth/cognito/exchange` | Troca o `code` Cognito por credenciais da plataforma. |

Habilitado apenas com `COGNITO_DOMAIN`, `COGNITO_CLIENT_ID` e
`COGNITO_USER_POOL_ID`. No signup, o `identity_api` delega a criação do tenant
ao `control_api` (`POST /api/v1/tenant/provision`) com `X-Service-Token`.

### Usuários — `/api/v1/user` (admin)

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `` | Cria usuário. |
| `GET` | `` | Lista usuários. |
| `GET` | `/{user_id}` | Detalha um usuário. |
| `PATCH` | `/{user_id}` | Atualiza parcialmente. |
| `DELETE` | `/{user_id}` | Remove; impede remover o último admin ativo. |

Rotas montadas com `Depends(require_admin)`: aceitam JWT com `is_admin=true`
ou `X-Service-Token` interno.

### Convites — `/api/v1/tenant`

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/{tenant_id}/invite` | Gera `invite:{token}` no Redis (TTL 48 h) e retorna `invite_token`. |

### Saúde

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET`/`HEAD` | `/health` | `SELECT 1` no Postgres; `200` ou `503` com `{"status","db"}`. Isento de rate limit. |

## Fluxo de autenticação

```
frontend ──login──> identity_api ──assina JWT RS256──> access_token
                         │
                         └── refresh token (cookie httpOnly) ──> Redis (revogação)

control_api / demais serviços ──validam access_token com JWT_PUBLIC_KEY
```

O `identity_api` assina com `JWT_PRIVATE_KEY`; os consumidores validam com
`JWT_PUBLIC_KEY`. Nenhum serviço consulta a tabela de usuários para autorizar
um JWT (as claims já carregam `is_admin` e os escopos de tenant).

## Dependências

| Dependência | Uso |
| ----------- | --- |
| Postgres | Usuários, tenants e catálogo; dono das migrations Alembic. |
| Redis (`REDIS_URL`, DB 1) | Convites e revogação de refresh token. |
| Redis (`RATE_LIMIT_STORAGE_URI`, DB 0) | Storage do rate limit (obrigatório em produção). |
| `control_api` | Provisionamento de tenant no signup Cognito. |
| Auth0 / Cognito | Provedores de identidade federada (opcionais). |

## Configuração principal

| Variável | Descrição |
| -------- | --------- |
| `DATABASE_URL` / `DB_CONNECT_TIMEOUT` | Conexão Postgres e timeout. |
| `JWT_PRIVATE_KEY` | PEM RSA (≥ 2048 bits) que assina os JWT; obrigatória. |
| `APP_KEY_ENCRYPTION_KEY` | Chave AES-256-GCM usada pela migration de backfill de `devices.app_key`; deve ser a mesma do `control_api`. |
| `SERVICE_TOKEN` | Token interno aceito como `X-Service-Token` (≥ 32 chars). |
| `RATE_LIMIT_STORAGE_URI` | `memory://` em dev/teste, Redis em produção. |
| `RATE_LIMIT_DEFAULT` / `RATE_LIMIT_LOGIN` | Limites globais e de login. |
| `REDIS_URL` | Redis de convites/revogação (DB 1). |
| `CONTROL_API_URL` / `CONTROL_API_TIMEOUT_SECONDS` | Destino do provisionamento de tenant. |
| `COGNITO_DOMAIN`, `COGNITO_CLIENT_ID`, `COGNITO_USER_POOL_ID`, `COGNITO_REGION`, `COGNITO_CLIENT_SECRET` | Configuração Cognito. |
| `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID`, `AUTH0_CLIENT_SECRET`, `AUTH0_AUDIENCE`, `AUTH0_SCOPE` | Configuração Auth0. |
| `SITE_URL`, `PLATFORM_APP_URL`, `ALLOWED_ORIGINS`, `POST_LOGIN_REDIRECT` | CORS, cookies e redirecionamentos. |
| `FORWARDED_ALLOW_IPS` | Redes de proxy confiáveis para `X-Forwarded-For`. |

## Como rodar e testar

```bash
# instalar (a partir de linx_core/)
poetry -C services/identity_api install

# rodar
poetry -C services/identity_api run uvicorn identity_api.main:app --reload

# no Compose
docker compose up -d identity_api

# testes (exigem Postgres em localhost:5432)
poetry -C services/identity_api run pytest
```

## Relações com outros serviços

- **control_api**: valida os JWT emitidos aqui (`JWT_PUBLIC_KEY`) e recebe o
  provisionamento de tenant no signup Cognito.
- **gateway**: encaminha `/api/v1/auth/*` e `/api/v1/tenant/{id}/invite` para
  o `identity_api`; o restante do plano de controle vai para o `control_api`.
- **integration_edge / telemetry_edge**: usam o `control_api` para validar API
  keys; a identidade de usuário não passa por eles.
- **docker_provisioner / workers**: não têm relação direta; consomem apenas o
  schema compartilhado (`linx_shared`).
