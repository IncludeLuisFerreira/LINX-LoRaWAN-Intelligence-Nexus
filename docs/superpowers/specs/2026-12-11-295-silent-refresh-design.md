# Silent refresh no reload + fila single-flight (#295)

## Intenção

Restaurar a sessão após F5/nova aba usando o cookie httpOnly de refresh e
garantir que uma rajada de `401` dispare **uma única** renovação. Sem flicker da
tela de login e sem loop de logout.

## Contexto verificado

- Backend já expõe `POST /api/v1/auth/refresh` (`identity_api/routes/auth.py`),
  devolvendo `{ access_token, token_type, expires_in }` e reemitindo o cookie
  `refresh_token` (`Path=/api/v1/auth`, httpOnly) com o mesmo valor/TTL — o
  refresh token **não é rotacionado**.
- `AuthProvider` mantém o access token apenas em memória e não tenta refresh na
  montagem; `AuthGuard` redireciona para `/login` sem esperar.
- Interceptor de resposta trata qualquer `401` como sessão morta, exceto
  substring `/auth/login`; não há single-flight.

## Decisões

- **Refresh centralizado em `services/api.ts`** (`refreshAccessToken`), consumido
  pelo `AuthProvider` e pelo interceptor. Evita ciclo de import (`auth.ts` já
  importa `api.ts`).
- **Single-flight**: uma única `Promise` por renovação; concorrentes aguardam a
  mesma Promise, que é limpa no `finally` (sucesso ou erro).
- **Rotas públicas de auth** em `PUBLIC_AUTH_PATHS` (`/auth/login`,
  `/auth/refresh`, `/auth/token`, `/auth/cognito/exchange`), comparadas por
  `pathname` exato (query/trailing slash/baseURL normalizados). Falsos positivos
  como `/users/auth/login-history` não casam.
- **`/auth/refresh` fora do fluxo de renovação**: `401` nele significa sessão
  morta e aciona o logout uma única vez (deduplicado pela ausência do token em
  memória), sem re-disparar refresh.
- **Retry**: requisição original marcada com `_retry` e reenviada com o novo
  Bearer; segundo `401` encerra a sessão (sem loop).
- **`AuthProvider.isInitializing`**: `true` até a tentativa inicial terminar;
  cancelamento via flag para o double-mount do StrictMode (a Promise
  compartilhada garante um só `POST`).
- **`AuthGuard`** renderiza `Spinner` de tela cheia enquanto inicializa.

## Escopo

- `client/frontend/src/services/api.ts`
- `client/frontend/src/services/auth.ts`
- `client/frontend/src/contexts/AuthContext.tsx`
- `client/frontend/src/components/AuthGuard.tsx`
- `client/frontend/src/mocks/handlers.ts` (refresh/logout no modo demo)
- `linx_core/services/identity_api/.../routes/auth.py` (`POST /auth/logout`)
- testes: `api.test.ts`, `AuthContext.test.tsx`, `AuthGuard.test.tsx`,
  `identity_api/tests/test_auth.py`

Fora de escopo: persistência de token em storage e logout do provedor OAuth.
