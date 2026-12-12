# Issue #297 — Hardening do cookie de refresh

## Intenção

Reduzir a superfície de ataque do cookie de refresh do `identity_api`:
impedir envio cross-site do cookie, bloquear requisições de refresh sem
origem confiável (CSRF), garantir rejeição de tokens `alg:none` e impedir
que o frontend publique um build com mocks habilitados.

## Decisões

1. **Cookie de refresh**
   - `SameSite=Strict` somente quando
     `identity_settings.environment` normalizado for `production`.
   - `Secure` usa `identity_settings.cookie_secure` (fonte única via
     `site_url`): `https://` → `Secure`, `http://` → sem `Secure`,
     independente do nome do ambiente.
   - Em `development`/`staging` mantém-se `SameSite=Lax`: o Vite (`:5173`)
     e a API (`:8000`) podem ser origens distintas e o ambiente local usa
     HTTP; `Strict` quebraria o fluxo direto (sem proxy).
2. **Anti-CSRF em `POST /api/v1/auth/refresh` e `POST /api/v1/auth/token`**
   - Exige o header `X-Requested-With: XMLHttpRequest` (case-insensitive no
     nome do header, valor exato).
   - Ausente ou diferente → `403` com detail curto
     (`Missing or invalid anti-CSRF header`); o header é opcional na
     assinatura só para preservar a semântica `403` (e não `422`).
   - No OpenAPI o parâmetro é documentado como `required: true`.
   - `X-Requested-With` foi adicionado ao `allow_headers` do CORS para que
     o browser não bloqueie a requisição legítima do frontend.
   - Não foi adotado double-submit cookie nem token CSRF stateful: o header
     customizado já impede submissão por formulário HTML cross-site e é
     barato de operar.
3. **`alg:none`**
   - Nenhuma mudança em `security.py`: `decode_access_token` e
     `decode_refresh_token` já usam `algorithms=["RS256"]` no PyJWT.
   - Cobertura explícita adicionada com token forjado (header `alg:none`,
     assinatura vazia) em testes unitários e no `/refresh`.
4. **Mock do frontend**
   - `Set-Cookie` do mock usa `Path=/api/v1/auth` e `SameSite=Strict`, mas
     **sem** `Secure`: o mock roda em `http://localhost` e o browser
     descartaria o cookie. O handler de `/auth/refresh` também valida
     `X-Requested-With` e responde `403` quando ausente.
5. **Gate de CI**
   - `scripts/check_mocks_disabled.sh` (lógica testável em
     `scripts/check_mocks_disabled.py` + fixtures) varre o repositório
     inteiro, incluindo `client/.env*`, `client/docker-compose*.yml`,
     `Dockerfile*` e `nginx*`.
   - Aceita `=` ou `:`, ignora linhas comentadas e rejeita valores truthy
     (`true`, `1`, `yes`, case-insensitive).

## Trade-offs

- `SameSite=Strict` em produção impede o envio do cookie em navegações
  cross-site, mas **não** quebra o fluxo normal: o frontend e a API são
  servidos pelo mesmo origin através do proxy do Vite/nginx, então o
  `POST /auth/refresh` é same-site. Apenas o primeiro carregamento vindo de
  um link externo chega sem o cookie; o silent refresh no reload restabelece
  a sessão. É o comportamento desejado para um cookie de refresh.
- Exigir `X-Requested-With` quebra clientes que chamavam `/refresh` ou
  `/token` sem o header; qualquer consumidor oficial precisa enviá-lo.
- O gate de CI cobre arquivos de env/Docker/nginx do repositório; um valor
  injetado dinamicamente em runtime não é detectado pelo scan estático.

## Arquivos

- `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- `linx_core/services/identity_api/src/identity_api/main.py`
- `linx_core/services/identity_api/tests/test_auth.py`
- `linx_core/services/identity_api/tests/test_security.py`
- `client/frontend/src/mocks/handlers.ts`
- `client/frontend/src/services/api.ts`
- `.github/workflows/frontend-ci.yml`
- `scripts/check_mocks_disabled.sh`
- `scripts/check_mocks_disabled.py`
- `scripts/test_check_mocks_disabled.py`
- `docs/superpowers/specs/2026-12-11-issue-297-refresh-cookie-hardening-design.md`
