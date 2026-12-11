# Issue #297 — Hardening do cookie de refresh

## Intenção

Reduzir a superfície de ataque do cookie de refresh do `identity_api`:
impedir envio cross-site do cookie, bloquear requisições de refresh sem
origem confiável (CSRF), garantir rejeição de tokens `alg:none` e impedir
que o frontend publique um build com mocks habilitados.

## Decisões

1. **Cookie de refresh**
   - `Secure` e `SameSite=Strict` somente quando
     `identity_settings.environment` normalizado for `production`.
   - Em `development`/`staging` mantém-se `SameSite=Lax` e sem `Secure`:
     o Vite (`:5173`) e a API (`:8000`) são origens distintas e o ambiente
     local usa HTTP; `Strict`/`Secure` quebrariam o fluxo.
2. **Anti-CSRF no `POST /api/v1/auth/refresh`**
   - Exige o header `X-Requested-With: XMLHttpRequest`.
   - Ausente ou diferente → `403` com detail curto
     (`Missing or invalid anti-CSRF header`).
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
   - `Set-Cookie` do mock passa a `SameSite=Strict`, mas **sem** `Secure`:
     o mock roda em `http://localhost` e o browser descartaria o cookie.
5. **Gate de CI**
   - Step no job `lint-and-test` (`client/frontend`) que falha se algum
     `.env*`, `Dockerfile*` ou `nginx*` habilitar `VITE_ENABLE_MOCKS=true`.

## Trade-offs

- `SameSite=Strict` em produção impede o envio do cookie em navegações
  cross-site (inclusive links externos para a aplicação), exigindo novo
  login/refresh no primeiro acesso vindo de fora. É o comportamento
  desejado para um cookie de refresh.
- Exigir `X-Requested-With` quebra clientes que chamavam `/refresh` sem o
  header; qualquer consumidor oficial precisa enviá-lo.
- O gate de CI cobre apenas arquivos de env/Docker/nginx do frontend; um
  valor injetado dinamicamente em runtime não é detectado por grep.

## Arquivos

- `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- `linx_core/services/identity_api/src/identity_api/main.py`
- `linx_core/services/identity_api/tests/test_auth.py`
- `linx_core/services/identity_api/tests/test_security.py`
- `client/frontend/src/mocks/handlers.ts`
- `.github/workflows/frontend-ci.yml`
- `docs/superpowers/specs/2026-12-11-issue-297-refresh-cookie-hardening-design.md`
