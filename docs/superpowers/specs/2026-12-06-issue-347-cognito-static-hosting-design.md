# Design — #347: Cognito, site estático S3/CloudFront e tenant no signup

**Issue:** #347 (relacionada a #275)

## Objetivo

Substituir o Auth0 do site institucional por Amazon Cognito, publicar o site
como estático no S3 atrás do CloudFront e criar/resolver `User` + `Tenant` no
primeiro login/cadastro, mantendo o fluxo de provisionamento existente
(`Application` → job → `docker_provisioner`).

## Decisões

- Site Astro 100% estático (sem adapter Node/Vercel e sem `/api/auth/*`).
- Autenticação server-side no `identity_api`, atrás do CloudFront:
  - `GET /api/auth/login` (Hosted UI; `?signup=1` usa `/signup`)
  - `GET /api/auth/callback`
  - `GET /api/auth/me`
  - `POST /api/auth/logout`
- CloudFront:
  - default e `/_astro/*` → S3 privado com OAC;
  - `/api/*` → ALB (target `identity_api:30080`), sem cache, encaminhando
    cookies/query/headers;
  - CloudFront Function reescreve `/about/` e `/about` para
    `/about/index.html`.
- Sessão do site: cookie `linx_session` httpOnly, SameSite=Lax, Secure em
  HTTPS, JWT RS256 do `identity_api` com TTL de 7 dias.
- Callback Cognito:
  1. valida `state` e troca `code` (PKCE S256);
  2. valida `id_token` (JWKS do user pool, issuer, audience, nonce);
  3. resolve `User` por e-mail; cria se não existir (senha aleatória, sem uso);
  4. resolve `Tenant`; se o usuário não tiver vínculo, cria tenant no
     ChirpStack e `TenantUser(is_admin=True)`;
  5. grava o cookie e redireciona para `POST_LOGIN_REDIRECT`.
- Plataforma (`client/frontend`): botão “Entrar com Cognito” usa o mesmo
  `/api/auth/login`, com `redirect_to` para `/auth/callback`. O callback do
  site emite um código de troca de curta duração (JWT de 2 min, `jti` gravado
  no Redis para uso único); a SPA troca em
  `POST /api/v1/auth/cognito/exchange` por um JWT próprio do `identity_api`
  (mesmo contrato de `/auth/login`). O login por senha continua disponível.
- CloudFront Function resolve diretórios e devolve 404 no edge para rotas
  estáticas desconhecidas, sem aplicar custom error responses que afetariam
  `/api/*`.
- Provisionamento continua por `Application` (não é criado app automático no
  signup). O tenant criado já permite ao usuário criar aplicações e disparar
  os jobs existentes.

## Não-objetivos

- Federação social/SAML.
- Criação automática de `Application` no signup.
- Alteração do contrato de provisionamento (`pending`, `provisioning`,
  `running`, `error`).
- Custom domain/ACM do CloudFront nesta entrega.

## Riscos

- `application_instances.host` continua sem preenchimento; a URL do tenant app
  não é exposta pelo fluxo.
- O callback depende de `SITE_URL` e `ALLOWED_ORIGINS` configurados no
  `identity_api`; sem isso, o redirect não é emitido.
