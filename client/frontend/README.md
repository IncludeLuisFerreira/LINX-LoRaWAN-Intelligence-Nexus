# Frontend - React + TypeScript + Tailwind CSS

Dashboard web do ambiente isolado do cliente (`client/frontend/`). Console de
gestão da plataforma LINX. Permite administrar **Tenants**,
**Applications** e **Devices** consumindo o `identity_api` do `linx_core`.
O login usa **Auth0 (Hosted UI + PKCE)** e o backend emite o JWT da
plataforma: o `access_token` fica apenas em memória e o `refresh_token` é
recebido em cookie `httpOnly` definido pelo `identity_api`.

## Stack

- **[Vite](https://vitejs.dev/)** — build tool e dev server.
- **[React 19](https://react.dev/)** + **TypeScript**.
- **[Tailwind CSS](https://tailwindcss.com/)** — design system com tokens de
  tema claro (fundo `slate-50`, superfícies brancas, acento azul).
- **[React Router](https://reactrouter.com/)** — roteamento SPA com `lazy`.
- **[Axios](https://axios-http.com/)** — cliente HTTP com `baseURL` `/api/v1`,
  interceptors JWT e `withCredentials` para o cookie `httpOnly` de refresh.
- **[Recharts](https://recharts.org/)** — gráfico de linha do dashboard de
  telemetria.
- **[React Hook Form](https://react-hook-form.com/) & [Zod](https://zod.dev/)** —
  formulários em modais com validação tipada.
- **[jwt-decode](https://github.com/auth0/jwt-decode)** — decodificação do
  payload do JWT para validar o `exp` no `AuthGuard`.
- **[Vitest](https://vitest.dev/) + [Testing Library](https://testing-library.com/)**
  — testes de unidade e integração (cobertura mínima de 70%).
- **[MSW (Mock Service Worker)](https://mswjs.io/)** — mocking de API e de
  WebSocket por contrato.
- **OxLint** / **Prettier** — qualidade e formatação.

## Transporte e portas

| Item | Valor |
| ---- | ----- |
| Dev server | Vite em `5173`, com proxy `/api` → `http://localhost:8000` e `/ws` → `VITE_WS_PROXY_TARGET`. |
| Container | nginx em `80` (SPA + proxy `/api/` e `/ws/`). |
| Borda HTTPS | `frontend-tls` publica `80` (redirect/ACME) e `443` (TLS 1.3), encaminhando para o nginx interno. |

O nginx interno **não** injeta `X-Service-Token`: `/api/` usa o access JWT do
browser e `/ws/` usa o ticket efêmero `?ticket=`. Por isso o serviço `frontend`
não deve ser publicado diretamente (ele confia em `X-Forwarded-Proto` da
borda).

## Navegação

Drill-down hierárquico com breadcrumbs:

```
/                                            → redireciona para /tenants
/login                                       → entrada Auth0 (redirect PKCE)
/auth/callback                               → troca do code e destino pós-login
/tenants                                     → lista de tenants
/orgs                                        → alias de /tenants (pós-login)
/tenants/:tenantId                           → workspace (Applications | Configurações)
/tenants/:tenantId/users                     → gestão de usuários (TenantAdminOnly)
/tenants/:tenantId/applications/:appId       → workspace (Devices | Configurações)
/devices                                     → lista global de devices
/rules                                       → regras de negócio (formulário + listagem)
/alerts                                      → alertas disparados pelo motor de regras (polling 5s)
/history                                     → histórico de telemetria por aplicação/device
/dashboard                                   → menu de aplicações para escolher o dashboard
/dashboard/:appId                            → dashboard de telemetria (gráfico de linha)
/onboarding                                  → wizard de cadastro de device (3 passos; aceita `?app=<id>` para pré-selecionar a aplicação)
```

O dashboard é acessível pelo item **Dashboard** da sidebar (que abre o menu
de aplicações) ou pelo botão **Ver dashboard** na página da aplicação.

## Estrutura

```text
frontend/
├── public/
│   └── mockServiceWorker.js
├── src/
│   ├── components/
│   │   ├── AuthGuard.tsx    # protege rotas autenticadas (token/exp)
│   │   ├── Can.tsx          # renderiza conteúdo conforme permissão (RBAC)
│   │   ├── QrScanner.tsx    # leitura de QR Code TR005 (câmera + manual)
│   │   ├── charts/          # TelemetryLineChart (Recharts)
│   │   ├── layout/          # AppShell, Sidebar, Topbar, PageHeader
│   │   └── ui/              # design system (Button, Card, Table, Modal, ...)
│   │       └── icons/       # ícones SVG inline
│   ├── contexts/
│   │   └── AuthContext.tsx  # provider/hook de autenticação JWT
│   ├── hooks/               # useAsyncData, telemetria, alertas, provisionamento
│   ├── mocks/               # handlers MSW (tenant, application, device, rule)
│   ├── pages/
│   │   ├── Login.tsx        # entrada Auth0 (PKCE + redirect)
│   │   ├── AuthCallback.tsx # troca do code e redireciona pós-login
│   │   ├── tenants/         # TenantListPage, TenantDetailPage, TenantFormModal
│   │   ├── users/           # Users (membros do tenant)
│   │   ├── applications/    # ApplicationDetailPage, ApplicationFormModal
│   │   ├── devices/         # DeviceListPage, DeviceNicknameModal
│   │   ├── rules/           # Rules (formulário e listagem de regras)
│   │   ├── alerts/          # Alertas disparados
│   │   ├── history/         # Histórico de telemetria
│   │   ├── dashboard/       # DashboardSelectPage, Dashboard (telemetria)
│   │   ├── onboarding/      # OnboardingWizard (scan → confirm → select app)
│   │   └── NotFound.tsx
│   ├── services/            # api, auth, tenant, app, device, rule, alert, telemetry, webhook, apiCredential, networkConnection
│   ├── utils/               # cn, format, tr005, jwt (exp/claims), dateRange
│   ├── routes.tsx
│   └── main.tsx
├── nginx.conf
├── nginx-tls.conf           # borda HTTPS (montada no serviço frontend-tls)
├── vitest.config.ts
└── vite.config.ts
```

## Autenticação (Auth0)

O client usa **Auth0 Hosted UI com Authorization Code + PKCE**. Não há
`client_secret` no browser e o access token fica apenas em memória.

1. `Login.tsx` monta a URL de `/authorize` do Auth0 (com `state`, `nonce`,
   `code_challenge` S256 e `audience`) e guarda o transient em `sessionStorage`.
   Um throttle de 60s evita loop de redirect quando o callback falha.
2. O Auth0 autentica o usuário e volta para `/auth/callback` com `code`/`state`.
3. `AuthCallback.tsx` valida o `state` contra o transient e chama
   `POST /api/v1/auth/auth0/exchange` com `code`, `code_verifier`, `nonce` e
   `redirect_uri`.
4. O `identity_api` troca o code server-side, valida `id_token`
   (assinatura via JWKS, issuer, audience e nonce) e emite o **access JWT da
   plataforma** (o mesmo contrato do `control_api`). O navegador nunca usa o
   `id_token` do Auth0 como bearer da API.
5. O `AuthContext` mantém o access token **apenas em memória**; o refresh
   token fica em cookie `httpOnly` definido pelo `identity_api`.
6. Após o login, a aplicação redireciona para `/tenants` (ou `/onboarding`
   quando o usuário ainda não tem tenant). `/orgs` continua como alias.

Em caso de `401`, o token em memória é limpo e o usuário é redirecionado para
`/login`. O botão **Sair** do topo limpa a sessão local e redireciona para
`/v2/logout` do Auth0 (`client_id` + `returnTo` permitido), encerrando também a
sessão SSO.

### Configuração do tenant Auth0

1. Crie uma aplicação **Single Page Application** e copie `domain` e
   `client_id` para `VITE_AUTH0_DOMAIN`/`VITE_AUTH0_CLIENT_ID`.
2. Cadastre a API da plataforma no Auth0 e use a mesma identifier em
   `VITE_AUTH0_AUDIENCE` e `AUTH0_AUDIENCE` (backend). **A audience é
   obrigatória**: sem ela o Auth0 emite token opaco (não JWT) e o login é
   recusado com mensagem explícita.
3. Em **Allowed Callback URLs**, **Allowed Logout URLs** e **Allowed Web
   Origins**, inclua as origens por ambiente, por exemplo
   `http://localhost:5173/auth/callback` e `http://localhost:5173`.
4. Para RBAC, habilite **Add Permissions in the Access Token** na API e
   conceda as permissões usadas pelo `Can` (`tenant:read`, `device:create`,
   `user:read`, etc.). O `identity_api` mapeia o e-mail verificado para o
   usuário local e emite `permissions`/`is_admin` no token da plataforma.
5. No backend, configure `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID`, `AUTH0_AUDIENCE`
   (e opcionalmente `AUTH0_CLIENT_SECRET`) e mantenha a origem da SPA em
   `PLATFORM_APP_URL`/`ALLOWED_ORIGINS`.

Sem essas variáveis o `/login` exibe “Auth0 não configurado” com a lista do
que falta, e `/api/v1/auth/auth0/exchange` responde `503`.

> **Demo offline:** o fluxo Auth0 real não é mockado pelo MSW. Para uma demo
> sem backend, use `VITE_ENABLE_MOCKS=true` **e** `VITE_AUTH_FAKE=true`: o
> `Login.tsx` cria um token sintético em memória (com `exp` e permissões) e
> entra direto em `/tenants`. Nunca habilite isso em produção.

### AuthGuard

As rotas autenticadas são envolvidas por `AuthGuard`, que:

- redireciona para `/login` quando não existe `access_token`;
- decodifica o `exp` do JWT com `jwt-decode` e, se expirado, faz logout e redireciona para `/login`;
- renderiza a rota normalmente quando o token é válido.

Tokens malformados ou sem `exp` são tratados como expirados.

### Controle de acesso na UI (`Can`)

As permissões são extraídas da claim `permissions` do JWT no login e expostas por `useAuth().permissions`. O componente `Can` renderiza os filhos apenas quando o usuário possui a permissão exigida:

```tsx
<Can permission="device:create">
  <button type="button">Novo dispositivo</button>
</Can>
```

Sem a permissão, o conteúdo não é renderizado. O RBAC no frontend é apenas uma camada de UX: a autorização efetiva continua sendo validada pelo backend.

### Gestão de usuários (UC02)

A tela `/tenants/:tenantId/users` lista os usuários, gera links de convite, altera papéis (`admin`/`member`) e desativa usuários. Ela é acessível pelo botão **Usuários** no detalhe do tenant e exige a permissão `user:read`; as ações exigem `user:create`, `user:update` e `user:delete`, respectivamente. A identidade do usuário vem das claims `sub`/`email` do JWT e impede auto-desativação, auto-rebaixamento e rebaixamento/desativação do último administrador ativo.

Com `VITE_ENABLE_MOCKS=true`, o MSW responde `GET/PATCH /user` e `POST /tenant/:tenant_id/invite`, permitindo testar o fluxo sem backend. O token de demo inclui as permissões `user:*` para que os gates do `Can` apareçam. O endpoint de convite e o campo `role` no PATCH ainda dependem da implementação no backend (issues #80 e acompanhamento do RBAC); o frontend já segue o contrato previsto.

---

## API consumida

O front consome o `identity_api` via `baseURL` `/api/v1`:

| Recurso     | Endpoints                                                                              |
| ----------- | -------------------------------------------------------------------------------------- |
| Auth        | `POST /auth/auth0/exchange`, `POST /auth/cognito/exchange`, `POST /auth/login` (legado/local), `POST /auth/refresh`, `POST /auth/logout`, `POST /auth/ws-ticket` |
| Tenant      | `POST/GET /tenant`, `GET/PATCH/DELETE /tenant/{id}`                                    |
| Application | `POST/GET /tenant/{tid}/applications`, `GET/PATCH/DELETE .../applications/{aid}`, `GET .../applications/{aid}/status` |
| Device      | `GET /devices?app_id=`, `POST /devices`, `PATCH /devices/{id}`, `DELETE /devices/{id}` |
| Profile     | `GET /device-profile/?app_id=`                                                         |
| Downlink    | `POST /downlinks` (`dev_eui`, `payload` base64, `f_port`, `confirmed`)                  |
| User        | `GET /user`, `PATCH /user/{id}` (`role` / `is_active`), `GET /auth/login-history`       |
| Membros     | `GET/POST /tenant/{tid}/members`, `DELETE /tenant/{tid}/members/{uid}`                 |
| Invite      | `POST /tenant/{tenant_id}/invite`                                                      |
| Rule        | `GET /rules`, `POST /rules` (`sensor_field`, `operator`, `threshold`, `action_type`)   |
| Alertas     | `GET /alerts` (`skip`/`limit` e cursor `since`)                                        |
| Webhooks    | `GET/POST /tenant/{tid}/applications/{aid}/webhooks`, `PATCH/DELETE .../{wid}`, `GET .../{wid}/deliveries` |
| API keys    | `GET/POST /tenant/{tid}/applications/{aid}/api-keys`, `POST .../{kid}/rotate`, `DELETE .../{kid}` |
| Network     | `GET/POST /tenant/{tid}/applications/{aid}/network-connections`, `DELETE .../{cid}`, `POST .../{cid}/rotate-ingest-token` |
| Telemetry   | `GET /telemetry?dev_eui=&limit=&before=`                                               |

> O `PATCH /devices/{id}` aceita apenas `nickname`.

> **`GET/POST /rules`:** o endpoint REST ainda não existe no `identity_api`
> (issue #90). Os handlers MSW (`VITE_ENABLE_MOCKS=true`) simulam a persistência
> em memória para permitir o uso e os testes da tela até o backend ser entregue.

> **Contratos OpenAPI (#217):** há dois artefatos com papéis distintos:
> `client/frontend/openapi-stub.yaml` é o subconjunto REST que o front consome,
> validado por `@redocly/cli` no `frontend-ci`; `docs/openapi-stub.json` é o
> `app.openapi()` do `identity_api` materializado, mantido em sincronia por teste
> (`identity_api/tests/test_openapi.py`). O `yaml` orienta o front; o `json` é a
> fonte de verdade em runtime.

Sem MSW e sem o endpoint real (issue #61), o hook de polling (issue #55) recebe
404 e, após falhas consecutivas, interrompe o polling e expõe `error`. Como o
badge (`ProvisioningStatus`) ainda não está integrado ao hook, nenhum estado
aparece na tela até essa integração.

## Status de provisionamento

O componente `ProvisioningStatus` (`src/components/ProvisioningStatus.tsx`) é um
badge de apresentação puro para os estados `pending`, `provisioning`, `running`
e `error`, com os rótulos "Pendente", "Provisionando", "Em execução" e "Erro".
O estado `provisioning` usa `animate-pulse`; todos os estados exibem o rótulo
textual, além da cor. O componente anuncia mudanças com `role="status"` e
`aria-live="polite"`.

O endpoint do backend ainda depende da issue #61 e o hook de polling
(`useProvisioningStatus`, issue #55) ainda não está integrado à tela. Com o MSW
habilitado (`VITE_ENABLE_MOCKS=true`), o handler simula a sequência
`pending -> provisioning -> running`. Para forçar um estado no desenvolvimento,
defina no console do navegador:

```js
localStorage.setItem('linx:mock-provisioning-status', 'error');
```

Recarregue a página para aplicar. Remova a chave para voltar à sequência:

```js
localStorage.removeItem('linx:mock-provisioning-status');
```

## Polling de status de provisionamento

O hook `useProvisioningStatus` (`src/hooks/useProvisioningStatus.ts`) consulta
`GET /api/v1/applications/{app_id}/status` a cada 3s (a primeira consulta é
imediata, no mount). O polling continua enquanto o status for `pending` ou
`provisioning` e para ao atingir `running` ou `error`. O intervalo é limpo ao
desmontar o componente e ao trocar de aplicação.

O serviço `applicationService.getStatus` valida o valor contra o contrato
(`PROVISIONING_STATUS_VALUES`): valores fora de `pending`/`provisioning`/
`running`/`error` são rejeitados, e o hook trata a rejeição como erro
transiente, mantendo o polling. Após falhas consecutivas (404, 500, rede ou
valor fora do contrato), o hook para, limpa o intervalo e expõe `error` para a UI.

## Dashboard de Telemetria

A rota `/dashboard/:appId` busca o histórico via
`GET /telemetry?dev_eui=<dev_eui>&limit=100`, que responde
`{ items, next_cursor }`, onde cada item é
`{ time, dev_eui, payload, rssi, snr, app_id, event_type }`. O gráfico plota
uma métrica numérica do `payload` (o usuário escolhe entre as chaves numéricas
disponíveis) em função do tempo, com `recharts`.

O select de device mostra o **nickname** (com fallback para o `dev_eui`) e
oferece a opção **"Todos os devices"**, que busca o histórico de cada device e
sobrepõe as séries em um gráfico multi-linha (uma linha por device).

O componente se recarrega ao trocar de device ou de aplicação. Em
desenvolvimento sem backend, o MSW serve uma série sintética (`VITE_ENABLE_MOCKS=true`).

### Tempo real (WebSocket)

O dashboard abre `WS /ws/telemetry/{app_id}` ao montar e aplica cada evento
recebido ao gráfico em ≤ 2s, sem refresh. A conexão é fechada no unmount ou na
troca de aplicação, e eventos de outro app/device são ignorados.

Em desenvolvimento, o dev server faz proxy de `/ws` para
`VITE_WS_PROXY_TARGET`. O browser pede um ticket efêmero ao `identity_api`
(`POST /auth/ws-ticket`) e o envia como `?ticket=` no handshake; o
`telemetry_consumer` valida o JWT `type=ws`. Com `VITE_ENABLE_MOCKS=true`, o
MSW ativa um mock de WebSocket que emite eventos a cada 2s.

### Fallback de polling (WebSocket offline)

Quando o WebSocket cai (`onclose`/`onerror`) ou fica preso em `connecting` por
mais de 5s sem `onopen`, o dashboard ativa um fallback REST: `useTelemetryPolling`
busca os itens mais recentes via `GET /telemetry?dev_eui=<dev_eui>&limit=50` a
cada 5s e os anexa ao gráfico pelo mesmo caminho do WebSocket (dedupe por
`(dev_eui, time, event_type)`). O `limit` é maior que 1 para não perder eventos
que chegam em rajada entre dois ticks; o dedupe descarta os já vistos.

O polling roda **indeterminadamente** enquanto o socket estiver `offline` — não
há reconexão de WebSocket nesta versão (issue #100). Quando a reconexão for
implementada, o status volta a `online` e o polling para sozinho.

Limitação de escopo: o fallback só cobre o **device selecionado**. No modo
**"Todos os devices"** o polling fica desativado, para não disparar N requisições
globais por tick.

## Status e última telemetria na aba Devices

A aba **Devices** da aplicação mostra o status operacional de cada sensor. O
front busca a telemetria mais recente por device com
`GET /telemetry?dev_eui=<dev_eui>&limit=1` e mantém um polling único de 30s
para todos os devices da tabela. Um device é exibido como **Online** quando a
última telemetria tem menos de 60s; sem telemetria, com timestamp inválido ou
com leitura mais antiga, aparece como **Offline**. A coluna **Última
telemetria** exibe o timestamp formatado e os valores escalares do payload em
formato pt-BR (`temperature: 24,5`, por exemplo). Enquanto a primeira resposta
de telemetria de um device não chega, as colunas novas exibem `…`.

Falhas em uma consulta de telemetria são isoladas por device. Se uma atualização
falhar, a última leitura conhecida é preservada e expira sozinha pela janela de
60s; a página não é substituída por um erro global. Cada onda de polling faz
uma requisição por device e não inicia outra enquanto a anterior estiver em
andamento. Para aplicações com muitos sensores, um endpoint de telemetria em
lote seria necessário.

Limitação de infraestrutura: o `telemetry_consumer` responde apenas pela
aplicação configurada no seu `APP_ID` e exige o `X-Service-Token` do serviço de
telemetria. O nginx do dashboard **não** injeta esse token no `/api`; o
roteamento/backend que atende o polling precisa apresentá-lo. Até o roteamento
por aplicação das issues de provisionamento estar completo, devices de outra
aplicação podem aparecer sempre offline.

## Nickname de device

Cada device aceita um `nickname` opcional (até 50 caracteres), útil para
identificar o sensor. Ele é informado no **passo 2 do onboarding** e pode ser
editado depois pelo ícone de lápis nas tabelas de devices (lista global e
página da aplicação), que abre o `DeviceNicknameModal`. Quando vazio, a UI
exibe o `dev_eui` como fallback. A edição usa `PATCH /devices/{id}` e é
metadado local — não é enviada ao ChirpStack.

## Leitura de QR Code (TR005)

O cadastro de device aceita leitura de QR Code no padrão LoRa Alliance
TR005 (`LW:SchemaID:JoinEUI:DevEUI:ProfileID`, com extensões opcionais,
conforme TR005 §4.2/§4.3). O passo 1 do `OnboardingWizard` abre o
`QrScanner`, que lê pela câmera com `html5-qrcode` ou aceita o código
digitado manualmente. A decodificação preenche DevEUI e JoinEUI.

A AppKey **não** faz parte do QR TR005: ela é gerada localmente
(`generateAppKey()`) e o mesmo valor deve ser programado no dispositivo
antes do join (OTAA).

## Wizard de Onboarding

A rota `/onboarding` oferece o cadastro guiado em 3 passos (também
acessível pela barra lateral):

1. **Ler QR Code** — `QrScanner` (câmera ou colagem manual do TR005).
2. **Confirmar dados** — DevEUI, JoinEUI e AppKey pré-preenchidos e
   editáveis (validação com Zod), além de um nickname opcional; o ProfileID
   lido do QR é exibido.
3. **Selecionar App** — escolha da aplicação e do Device Profile. O
   wizard consulta `GET /device-profile/?app_id=` e, se o ProfileID do QR
   corresponder ao `id` ou `name` de um perfil, já o pré-seleciona (senão
   usa o primeiro).

O envio chama `POST /devices` com o contrato real (`dev_eui`, `join_eui`,
`app_key`, `app_id`, `device_profile_id`, `nickname`) e redireciona para
`/devices` em caso de sucesso.

A câmera exige _secure context_ — funciona em `localhost` ou HTTPS, não
em HTTP via IP de LAN. Para testar sem QR físico, cole um código como:

```
LW:D0:1122334455667788:AABBCCDDEEFF0011:AABB1122
```

## Desenvolvimento

```bash
cd frontend
npm install
npm run dev
```

O dev server faz **proxy de `/api` para `http://localhost:8000` e de `/ws` para
`VITE_WS_PROXY_TARGET`** (configurado em `vite.config.ts`), então não há CORS
envolvido. O `/api` usa o access JWT mantido em memória pelo browser
(`Authorization: Bearer`); não injete `X-Service-Token` nele. O `/ws` usa um
ticket efêmero (`?ticket=`) obtido em `POST /auth/ws-ticket`; o
`telemetry_consumer` valida o JWT `type=ws` com `JWT_PUBLIC_KEY`, senão fecha
com `4401`. Suba o `identity_api` no host em `http://localhost:8000` para o
`/api`. O `/ws` usa `VITE_WS_PROXY_TARGET`, que precisa apontar para um
`telemetry_consumer` alcançável a partir do host: publique ou encaminhe a porta
interna `8000` dele para outra porta local (por exemplo `8001`) e defina
`VITE_WS_PROXY_TARGET=http://localhost:8001` no `.env.local`. No Compose o
`telemetry_consumer` não publica porta no host.

### Scripts

```bash
npm run dev          # dev server
npm run build        # typecheck + build de produção
npm run lint         # oxlint
npm run format       # prettier
npm test             # vitest (run)
npm run test:watch   # vitest (watch)
npm run test:coverage # vitest com cobertura (mínimo 70%)
```

### Variáveis

| Variável               | Default                 | Descrição                                                                                                                          |
| ---------------------- | ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `VITE_API_URL`         | `/api/v1`               | Base URL da API (relativo; resolvido pelo proxy).                                                                                  |
| `VITE_WS_URL`          | vazio                   | Base URL do WebSocket de telemetria. Vazio resolve para a mesma origem (`ws`/`wss`).                                               |
| `VITE_WS_PROXY_TARGET` | `http://localhost:8011` | Alvo do proxy `/ws` no dev server. Aponte para um `telemetry_consumer` alcançável. |
| `VITE_ENABLE_MOCKS`    | `false`                 | Liga o MSW no bundle. Use `true` para demos sem backend.                                                                           |
| `VITE_AUTH0_DOMAIN`    | vazio (obrigatório)     | Domínio do tenant Auth0, sem `https://` (ex.: `empresa.us.auth0.com`).                                                             |
| `VITE_AUTH0_CLIENT_ID` | vazio (obrigatório)     | Client ID da aplicação SPA no Auth0.                                                                                               |
| `VITE_AUTH0_AUDIENCE`  | vazio (obrigatório)     | Identifier da API no Auth0; garante access token JWT (não opaco). Deve casar com `AUTH0_AUDIENCE` no backend.                      |
| `VITE_AUTH0_SCOPE`     | `openid profile email`  | Escopos OIDC pedidos na Hosted UI.                                                                                                 |
| `VITE_AUTH_FAKE`       | `false`                 | Demo offline: com `VITE_ENABLE_MOCKS=true`, cria token sintético em memória. Nunca use em produção.                                |
| `VITE_DEV_LOGIN`       | `false`                 | Login local de desenvolvimento: exibe formulário e-mail/senha que chama `POST /api/v1/auth/login` (backend real), sem Auth0.       |

## Docker

Build multi-stage (Node → nginx). O `nginx.conf` faz fallback do SPA e proxy
de `/api/` para `BACKEND_URL` e de `/ws/` para `WS_BACKEND_URL`. Nem `/api/`
nem `/ws/` injetam `X-Service-Token`: o `/api/` usa o access JWT em
`Authorization: Bearer` e o `/ws/` usa o ticket efêmero `?ticket=` validado
pelo `telemetry_consumer`.

```bash
docker build -t frontend:dev .
docker run --rm -p 8080:80 \
  -e BACKEND_URL=http://host.docker.internal:8000 \
  -e WS_BACKEND_URL=http://host.docker.internal:8000 \
  frontend:dev
```

Vite inlineia as variáveis em **build time**; a imagem de produção precisa
receber os `ARG` do Auth0 no build (o Compose e o workflow de publish passam
por ambiente). Sem eles a SPA sobe exibindo “Auth0 não configurado”:

```bash
docker build -t frontend:dev \
  --build-arg VITE_AUTH0_DOMAIN=empresa.us.auth0.com \
  --build-arg VITE_AUTH0_CLIENT_ID=<client_id_spa> \
  --build-arg VITE_AUTH0_AUDIENCE=https://api.linx.example \
  .
```

Outros `ARG` de build: `VITE_ENABLE_MOCKS` (default `false`), `VITE_DEV_LOGIN`
(default `false`) e `REQUIRE_AUTH0_CONFIG` (default `false`; use `true` em
publish/release para falhar o build se o bundle sair sem Auth0).
`BACKEND_URL` e `WS_BACKEND_URL` são variáveis de runtime do nginx; a CSP usa
`AUTH0_DOMAIN` (default `*.auth0.com`).

Para habilitar mocks em um container de demonstração:

```bash
docker build --build-arg VITE_ENABLE_MOCKS=true -t frontend:demo .
```

> **Atenção:** o `docker run -p 8080:80` acima serve apenas para
> desenvolvimento. O nginx interno confia no header `X-Forwarded-Proto` para
> propagar o esquema ao `/api` e ao `/ws`; em produção exponha o dashboard
> somente atrás da borda TLS (`frontend-tls`), que sobrescreve esse header.
> Com a porta acessível diretamente, um cliente poderia forjá-lo.

## HTTPS no deploy (issue #73)

O compose de `client/` expõe o dashboard somente pela borda `frontend-tls`
(`nginx:1.27-alpine`): a porta `80` serve somente o desafio HTTP-01 do Certbot
e redireciona todo o resto para `https://$host$request_uri`; a porta `443`
termina o TLS e faz proxy para o nginx interno do serviço `frontend` (que
continua cuidando de `/api`, `/ws` e do fallback da SPA). O certificado é
emitido pelo Let's Encrypt via **webroot** e renovado por
`scripts/frontend-cert.sh`.

### Pré-requisitos

- domínio público com registro **A** apontando para o host (não é possível
  obter certificado válido sem um domínio);
- portas `80` e `443` liberadas no Security Group/firewall;
- Docker + Compose V2 e `openssl` no host.

### Emissão

```bash
cd client
cp .env.example .env   # preencha FRONTEND_DOMAIN e LE_EMAIL
export FRONTEND_DOMAIN=dashboard.seudominio.com
export LE_EMAIL=admin@seudominio.com

# cria um certificado autoassinado de 1 dia só para o nginx subir e responder
# ao desafio, emite o certificado real e recarrega a borda:
./scripts/frontend-cert.sh issue
```

Use `LE_STAGING=1` enquanto testar (evita o limite de requisições do Let's
Encrypt). Os PEMs publicados ficam em `client/certs/` (gitignored) e o estado
do Certbot em `client/certbot/` (gitignored).

### Verificação

```bash
curl -I http://$FRONTEND_DOMAIN    # 301 -> https://$FRONTEND_DOMAIN
curl -I https://$FRONTEND_DOMAIN   # 200
curl -vkI https://$FRONTEND_DOMAIN # handshake TLSv1.3 (TLS 1.2 rejeitado), emissor Let's Encrypt
FRONTEND_DOMAIN=$FRONTEND_DOMAIN ./scripts/frontend-cert.sh status
```

### Renovação

O certificado vale 90 dias. Agende no host (cron), no mesmo diretório:

```bash
0 3 * * * cd /caminho/LINX/client && FRONTEND_DOMAIN=dashboard.seudominio.com ./scripts/frontend-cert.sh renew
```

O comando renova via certbot, republica os PEMs e recarrega o nginx da borda.

### Sem domínio (apenas desenvolvimento local)

É possível subir a borda com certificado **autoassinado** para validar o
config localmente; o navegador exibirá aviso e o critério "certificado válido"
da issue **não** é atendido nesse modo:

```bash
# na raiz do repositório
TLS_CERT_DIR="$PWD/client/certs" TLS_CERT_HOST=localhost \
  ./deploy/scripts/gen-self-signed-cert.sh
docker compose -f client/docker-compose.yml up -d --build frontend-tls
curl -kI https://localhost   # 200 com certificado autoassinado
```

A validação de CI da borda roda `scripts/check-nginx-tls.sh` (diretivas +
`nginx -t` + handshake TLS 1.3 real e rejeição de 1.2) e a guarda de headers de
segurança cobre o HSTS do bloco TLS.
