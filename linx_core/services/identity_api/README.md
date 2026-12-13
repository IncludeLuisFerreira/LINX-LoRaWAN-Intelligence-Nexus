# identity_api

Serviço REST (FastAPI) de **identidade e autenticação** do linx_core. É o dono
das tabelas de usuário e da emissão de credenciais da plataforma (access JWT
RS256, refresh em cookie httpOnly, tickets efêmeros de WebSocket). Após a
migração #334, todo o domínio de catálogo/tenant foi movido para o
`control_api`; aqui sobrou identidade, users, convites e os provedores de login.

- Pacote: `identity_api`
- Porta interna: `8000` (no Compose publicada em `127.0.0.1:8001`)
- Migrations Alembic próprias: `migrations/`

## Estrutura

```
identity_api/
├── Dockerfile
├── docker-entrypoint.sh
├── migrations/                 # Alembic (users, tenants, catálogo)
├── pyproject.toml
├── src/identity_api/
│   ├── main.py                 # create_app + lifespan
│   ├── config.py               # IdentitySettings (validação de segredos)
│   ├── security.py             # JWT RS256, hashing argon2, cookies
│   ├── cognito.py              # OAuth/OIDC Amazon Cognito
│   ├── auth0.py                # troca code do Auth0 (PKCE)
│   ├── federated_identity.py   # resolve/provisiona usuário via IdP
│   ├── rate_limit.py           # slowapi + middleware
│   ├── redis_client.py         # Redis de convites/exchange (DB 1)
│   └── routes/
│       ├── auth.py             # /api/v1/auth (login/token/refresh/...)
│       ├── auth0_auth.py       # /api/v1/auth/auth0/exchange
│       ├── cognito_auth.py     # /api/auth/* (site institucional)
│       ├── invite.py           # /api/v1/tenant/{id}/invite
│       └── user.py             # /api/v1/user (admin-only)
└── tests/
```

## Rotas

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET`  | `/health` | Health check do banco (`200`/`503`). |
| `POST` | `/api/v1/auth/login` | Login e-mail/senha; devolve access token e seta cookie de refresh. |
| `POST` | `/api/v1/auth/token` | Login OAuth2 password flow (exige header anti-CSRF `X-Requested-With`). |
| `POST` | `/api/v1/auth/refresh` | Renova o access token a partir do cookie de refresh. |
| `POST` | `/api/v1/auth/logout` | Limpa o cookie de refresh (`204`). |
| `POST` | `/api/v1/auth/ws-ticket` | Emite ticket efêmero para o WebSocket de telemetria. |
| `POST` | `/api/v1/auth/auth0/exchange` | Troca o `code` do Auth0 por um access JWT da plataforma (#370). |
| `POST` | `/api/v1/auth/cognito/exchange` | Troca o código do Cognito por um access JWT. |
| `GET`  | `/api/auth/login` / `/callback` / `/me` / `/logout` | Fluxo OIDC do site institucional via Cognito. |
| `POST` | `/api/v1/tenant/{tenant_id}/invite` | Gera convite admin-only (token no Redis, TTL 48h). |
| `POST` `GET` `PATCH` `DELETE` | `/api/v1/user[/{user_id}]` | CRUD de usuários (admin JWT ou `X-Service-Token` interno). |

O Swagger (`/docs`) só é exposto fora de produção (`ENVIRONMENT != production`).

## Configuração (principais variáveis)

| Variável | Uso |
| -------- | --- |
| `DATABASE_URL` | Conexão Postgres (obrigatória; placeholder rejeitado). |
| `JWT_PRIVATE_KEY` | Chave RSA privada PEM (≥2048 bits) que assina os tokens. Obrigatória. |
| `APP_KEY_ENCRYPTION_KEY` | Chave mestra AES-256-GCM para `devices.app_key` (migration/backfill). |
| `SERVICE_TOKEN` | Token de chamadas internas (`X-Service-Token`, ≥32 chars). |
| `REDIS_URL` | Redis de convites (DB `/1`) e exchange de código. |
| `RATE_LIMIT_STORAGE_URI` | `memory://` (dev) ou Redis em produção. |
| `RATE_LIMIT_DEFAULT` / `RATE_LIMIT_LOGIN` | Limites globais de login/token. |
| `CONTROL_API_URL` | Destino do provisionamento de tenant no signup Cognito. |
| `COGNITO_*` | Habilita `/api/auth/*` quando domain/client/user pool existem. |
| `AUTH0_*` | Habilita `/api/v1/auth/auth0/exchange` (exige audience). |
| `SITE_URL`, `ALLOWED_ORIGINS`, `PLATFORM_APP_URL` | Origens de redirect/CORS/cookies. |

Em produção o serviço recusa subir com `memory://` no rate limit e avisa se
`SITE_URL` não for HTTPS (cookie de refresh sem `Secure`).

## Execução

```bash
poetry install
poetry run uvicorn identity_api.main:app --reload            # host: :8000
poetry run alembic -c ../../alembic.ini upgrade head         # migrations
```

## Testes

```bash
poetry run pytest    # exige Postgres acessível em localhost:5432
```
