# Issue #90 — serviço `controle_api` + `POST /api/v1/rules`

## Intenção

Inaugurar o serviço de plano de controle (`controle_api`) com o primeiro
endpoint de domínio: `POST /api/v1/rules`. A regra é persistida no PostgreSQL
global com `tenant_id`/`application_id`, replicada ao tenant via gRPC
`SyncRule` e reenviada em caso de falha, sem perder a regra. O serviço valida o
access JWT com a chave pública do `identity_api`, sem consultar as tabelas de
usuário dele (anti-corruption layer).

O nome canônico é **`controle_api`**, conforme decisão do responsável pela
issue em 2026-12-04. O body da issue ainda menciona `controle_api` e o título
menciona `saas_api`; este desenho fixa `controle_api`.

## Objetivos

- Criar `linx_core/services/controle_api/` com a mesma estrutura operacional do
  `identity_api`: pacote em `src/`, `pyproject.toml`, Dockerfile, entrypoint,
  migrations próprias e testes.
- `POST /api/v1/rules` autenticado por access JWT RS256:
  - valida assinatura, expiração, `type=access` e `sub`;
  - não lê `user`, `tenant_user` nem qualquer tabela de identidade.
- Persistir a regra no PostgreSQL global com `tenant_id` e
  `application_id`, validando que a aplicação pertence ao tenant.
- Replicar a regra via gRPC `SyncRule` (contrato `proto/linx_agent.proto`,
  issue #98 no lado receptor).
- Tratar falha de replicação com log e retry durável:
  - a regra nunca é descartada por falha de gRPC;
  - status/erro/tentativas ficam persistidos;
  - um loop em background reenvia com backoff exponencial.
- Roteamento na borda sem mudar a URL externa `/api/v1/...`:
  - `/api/v1/auth` → `identity_api`;
  - `/api/v1/rules` → `controle_api`;
  - demais rotas → `identity_api` (os routers de domínio existentes ainda não
    foram movidos; isso é a issue #334).
- Fazer o frontend usar o gateway de verdade: `BACKEND_URL=http://gateway:8000`
  e o `frontend` na rede `linx-network`. Sem isso o browser continuaria indo
  direto ao `identity_api` e `/api/v1/rules` daria 404.
- Atualizar CI, Compose e documentação operacional do serviço.

## Não-objetivos

- Implementar `GET /api/v1/rules`, update ou delete. A issue #90 pede apenas o
  `POST`; a tela do frontend (#86) usa mock e a listagem real fica para outra
  issue.
- Implementar o receptor `SyncRule` no tenant (issue #98), o motor de regras
  (#94) ou o envio de violações (`ReportViolation`).
- Mover routers de tenant/application/device/job do `identity_api` (issue
  #334).
- Implementar autorização por tenant (`TenantUser`) ou RBAC novo. O JWT atual
  não carrega `tenant_id`; ver "Limitações conhecidas".
- Alterar código do `identity_api`. A única mudança que o afeta é a publicação
  da porta no Compose, que passa a ser responsabilidade do gateway.
- TLS/mTLS no canal SaaS → tenant. O contrato e a segurança do receptor serão
  definidos na #98; o cliente aceita token de serviço opcional por metadado.
- Alterar o nginx TLS ou qualquer outra parte do stack `client/` além do
  necessário para o roteamento (`BACKEND_URL`, rede do `frontend` e docs).

## Restrições

- Working tree compartilhado: commits explícitos, sem `git add .`, sem comandos
  destrutivos.
- Não tocar em arquivos de outros agentes.
- Python 3.12, FastAPI 0.141.x, SQLAlchemy 2.x, psycopg 3, grpcio 1.x.
- PostgreSQL global único do plano de controle; migrations não podem colidir
  com a cadeia Alembic do `identity_api`.
- URL externa inalterada para o frontend: o browser continua chamando
  `/api/v1/...` no mesmo host/porta.
- Testes e lint reais antes de cada commit; CI do `backend-ci.yml` cobre
  `linx_core/**`.

## Contexto verificado

- `identity_api` assina JWT RS256 com `JWT_PRIVATE_KEY` e valida o usuário no
  banco (`identity_api/security.py`). O `controle_api` **não** pode repetir a
  consulta ao banco de identidade.
- O `linx_shared` já concentra `Settings`, engine/sessão SQLAlchemy, models e
  stubs gRPC (`linx_agent_pb2_grpc.AgentBridgeStub` tem `SyncRule`).
- O `agent_bridge` é servidor do lado SaaS (`GetAppConfig`) e **não** faz relay
  para o tenant.
- O `client_agent` atual só tem cliente gRPC; não hospeda servidor
  `AgentBridge`. O receiver `SyncRule` é a issue #98.
- `application_instances.host` existe no schema, mas o provisioner atual não o
  preenche; `port` é a porta HTTP do container do tenant, não uma porta gRPC.
- Não existe gateway HTTP no repositório. A porta `8000` do host é publicada
  diretamente pelo `identity_api`; o frontend usa `BACKEND_URL` para alcançar
  o backend.
- O `client/frontend/nginx.conf` encaminha todo `/api/` para `BACKEND_URL`, e
  o `client/.env.example` aponta para `http://identity_api:8000`. O stack
  `client` não entra na rede `linx-network`. Portanto, criar o gateway sem
  ajustar o `BACKEND_URL` e a rede do `frontend` deixaria o browser fora do
  roteamento novo.
- O Compose não faz roteamento por path; é necessário um proxy (nginx) para
  atender ao requisito.

## Decisões e alternativas

### 1. Replicação: lado SaaS apenas (escolhida)

**Alternativas consideradas:**

1. Implementar também um receptor mínimo no `client_agent` para fechar o E2E.
   Rejeitada: invade a issue #98 e duplica o contrato de persistência do
   tenant.
2. Segurar o PR até a #98. Rejeitada: bloqueia a entrega do serviço e do
   endpoint, que têm valor independente.
3. **Escolhida:** implementar o emissor `SyncRule` no `controle_api`, com
   resolução de destino, retry durável e testes contra um servidor gRPC fake.
   O E2E real fica explicitamente dependente da #98.

**Consequência:** a verificação manual "tenant registra no log" só passa após a
#98 (ou com um servidor fake no teste de integração). O PR deve declarar isso
sem ambiguidade.

### 2. Resolução do destino do tenant

O `controle_api` resolve o alvo em duas etapas:

1. `TENANT_AGENT_GRPC_TARGET` explícito (dev/teste ou tenant único);
2. senão, `application_instances.host` da aplicação +
   `TENANT_AGENT_GRPC_PORT` (default `50053`).

Se não houver `host`, a replicação falha com erro persistido
`tenant agent endpoint unavailable` e entra no retry. Isso torna visível a
pendência de provisionamento em vez de perder a regra. A #98 deve definir a
porta e o provisionamento do endpoint; a porta fica configurável para não
fixar um contrato prematuro.

### 3. Retry: status na própria regra + loop em background (escolhida)

**Alternativas:**

1. Retry inline com `sleep` no request: bloqueia o cliente e não sobrevive a
   restart. Rejeitada.
2. Outbox separada: mais normalizada, porém adiciona tabela/worker e não é
   necessária porque a própria regra persistida é a fonte de verdade.
3. **Escolhida:** campos de sincronização na tabela `rule` (`sync_status`,
   `sync_attempts`, `last_sync_error`, `next_sync_attempt_at`, `synced_at`) e
   um loop no lifespan do `controle_api`.

O `POST` faz uma tentativa imediata. Sucesso → `synced`; falha → `pending` com
backoff e log. O loop seleciona `pending` vencidas com
`FOR UPDATE SKIP LOCKED`, tenta novamente e, ao esgotar
`RULE_SYNC_MAX_ATTEMPTS`, marca `failed` com log de erro. A semântica é
**at-least-once**: o receptor deve tratar `SyncRule` como idempotente por
`rule.id` (a #98 já persiste por id).

Detalhes para não deixar regra presa ou contagem ambígua:

- a regra nasce com `sync_attempts=0` e `next_sync_attempt_at=NULL`;
- o loop considera `next_sync_attempt_at IS NULL OR next_sync_attempt_at <= now()`
  como vencida — uma regra `pending` sem agendamento nunca fica órfã;
- cada chamada `SyncRule` (inclusive a imediata e a bem-sucedida) incrementa
  `sync_attempts`;
- `Ack.ok=false` é falha de replicação: grava `Ack.error` em
  `last_sync_error`, agenda retry e, ao esgotar, marca `failed`;
- o POST e o loop disputam a mesma regra com um **claim atômico**:
  `UPDATE rule SET next_sync_attempt_at=now()+TTL WHERE id=... AND
  sync_status='pending' AND (next_sync_attempt_at IS NULL OR <= now())`.
  Só quem vence o UPDATE envia o `SyncRule`; se o processo cair, o TTL
  libera a regra para o retry. Reenvio duplicado por falha de commit continua
  aceitável porque o receptor é idempotente.

### 4. Autenticação JWT via `linx_shared` (escolhida)

Adicionar ao `linx_shared` uma função pura de validação de access token RS256
(`decode_access_token(token, public_key)`), sem FastAPI e sem banco. O
`controle_api` implementa a dependency FastAPI que extrai o Bearer e chama a
função compartilhada.

**Alternativas rejeitadas:** usar `JWT_PRIVATE_KEY` no `controle_api` (viola
least privilege) e chamar o `identity_api` a cada request (acoplamento e
latência desnecessários).

**Limitação conhecida:** sem consultar `user`, o serviço não detecta usuário
desativado/revogado durante a validade do access token (15 min). Isso é
inerente à anti-corruption layer pedida; a alternativa seria um endpoint de
introspecção no `identity_api`, fora do escopo.

### 5. Escopo da regra: derivar `tenant_id` da aplicação (escolhida)

O payload exige `application_id`. `tenant_id` é opcional: se vier, precisa ser
igual ao `tenant_id` da aplicação; se não vier, é derivado. Isso evita pares
 inconsistentes e reduz o payload do frontend.

### 6. Migration: cadeia própria do `controle_api` (escolhida)

**Alternativas:**

1. Adicionar a migration na cadeia do `identity_api`: menor esforço, mas viola
   a instrução de não tocar no `identity_api` e mantém ownership errado.
2. `create_all` no startup: não é migration, não serve para produção.
3. **Escolhida:** `controle_api/alembic.ini` + `migrations/` próprios, com
   `version_table = alembic_version_controle_api` para não colidir com
   `alembic_version` do `identity_api`. O entrypoint do serviço aplica sua
   cadeia antes de subir o uvicorn. O advisory lock compartilhado do
   `linx_shared` serializa as duas cadeias no mesmo banco.

**Ordem no banco:** `rule` tem FKs para `tenant` e `application`, criadas
pela cadeia do `identity_api`. Como o advisory lock serializa mas não ordena,
o entrypoint do `controle_api` tenta `alembic upgrade head` em loop (30
tentativas, 3 s entre elas), no mesmo padrão do `identity_api`. Se o
`controle_api` ganhar a corrida, a migration falha, o Postgres faz rollback da
transação e a próxima tentativa ocorre depois que o `identity_api` criou as
tabelas. No CI, a ordem é explícita: identity primeiro, `controle_api` depois.

### 7. Borda: gateway nginx no `linx_core` (escolhida)

**Alternativas:**

1. Rotear no nginx do frontend (`client/frontend/nginx.conf`): funciona, mas
   coloca roteamento de backend no stack do cliente e não atende à instrução
   de configurar no `linx_core/docker-compose.yml`.
2. Roteamento só por DNS/Compose: impossível por path.
3. **Escolhida:** serviço `gateway` (nginx) no Compose do `linx_core`,
   publicando `8000` no host. O `identity_api` deixa de publicar a porta no
   host e fica acessível apenas na rede. O gateway encaminha:
   - `location ^~ /api/v1/auth` → `identity_api:8000`;
   - `location ^~ /api/v1/rules` → `controle_api:8000`;
   - `location /` → `identity_api:8000`.

Headers `X-Forwarded-*` são preservados. O gateway adiciona
`X-Routed-To: identity_api|controle_api` para tornar a verificação explícita.
A URL externa `http://host:8000/api/v1/...` permanece a mesma.

**Roteamento completo:** para o browser usar o gateway, o mínimo em
`client/` também muda:

- `client/.env.example` e a documentação passam a usar
  `BACKEND_URL=http://gateway:8000`;
- o serviço `frontend` entra na rede externa `linx-network` (o gateway também
  entra), para resolver `gateway` pelo DNS do Compose;
- `frontend-tls` continua encaminhando para `frontend`, e a URL que o browser
  vê não muda (`/api/v1/...` no mesmo host).

**Bind:** o gateway publica `${GATEWAY_BIND_IP:-127.0.0.1}:8000:8000`.
`IDENTITY_API_BIND_IP` deixa de existir no Compose; o default loopback é
mantido para não expor o gateway a clientes da LAN sem proxy.

## Contrato da API

`POST /api/v1/rules` — requer `Authorization: Bearer <access JWT>`.

Request:

```json
{
  "application_id": "uuid",
  "tenant_id": "uuid (opcional; se ausente, derivado)",
  "sensor_field": "temperatura",
  "operator": ">",
  "threshold": 40.0,
  "action_type": "downlink"
}
```

Validações:

- `operator` ∈ `>`, `<`, `==`, `!=`;
- `action_type` ∈ `downlink`, `telegram`, `email`;
- `threshold` finito;
- `sensor_field` não vazio, até 100 caracteres;
- aplicação existe (404 se não);
- `tenant_id`, se enviado, coincide com o da aplicação (422 se não).

Resposta `201`:

```json
{
  "id": "uuid",
  "tenant_id": "uuid",
  "application_id": "uuid",
  "sensor_field": "temperatura",
  "operator": ">",
  "threshold": 40.0,
  "action_type": "downlink",
  "sync_status": "synced|pending|failed",
  "sync_attempts": 1,
  "synced_at": "2026-12-04T12:00:00Z",
  "created_at": "...",
  "updated_at": "..."
}
```

Erros: `401` sem/invalid JWT; `404` aplicação inexistente; `422` payload ou
tenant inconsistente; `500` falha de persistência. Falha de replicação **não**
muda o status HTTP: a regra foi criada e o retry é durável.

## Modelo de dados

Tabela `rule` (PostgreSQL global):

| Coluna | Tipo | Regra |
| --- | --- | --- |
| `id` | UUID PK | `uuid4` |
| `tenant_id` | UUID FK `tenant.id` | `ON DELETE CASCADE`, not null |
| `application_id` | UUID FK `application.id` | `ON DELETE CASCADE`, not null |
| `sensor_field` | varchar(100) | not null |
| `operator` | varchar(2) | check `>`, `<`, `==`, `!=` |
| `threshold` | double precision | not null |
| `action_type` | varchar(20) | check `downlink`, `telegram`, `email` |
| `sync_status` | varchar(20) | check `pending`, `synced`, `failed`; default `pending` |
| `sync_attempts` | integer | default 0 |
| `last_sync_error` | text | nullable |
| `next_sync_attempt_at` | timestamptz | nullable |
| `synced_at` | timestamptz | nullable |
| `created_at` / `updated_at` | timestamptz | not null |

Índices: `(sync_status, next_sync_attempt_at)` para o retry e
`application_id` para consultas futuras.

## Fluxo

1. Dependency de auth valida o Bearer JWT com a chave pública.
2. Rota valida a aplicação e deriva/valida o tenant.
3. Insere a regra como `pending` em uma transação e faz commit.
4. Tenta `SyncRule` imediatamente via gRPC.
5. Sucesso: atualiza `sync_status=synced`, `synced_at`, limpa erro e commita.
6. Falha: incrementa `sync_attempts`, grava `last_sync_error`, agenda backoff e
   commita; loga `rule sync failed`.
7. Loop de retry roda a cada `RULE_SYNC_INTERVAL_SECONDS`, pega regras
   `pending` vencidas e repete 4–6. Ao atingir o máximo, marca `failed` e loga.
8. A resposta devolve a regra com o estado de sync atual.

## Configuração

Novas variáveis do `controle_api`:

| Variável | Default | Uso |
| --- | --- | --- |
| `DATABASE_URL` | obrigatória | PostgreSQL global |
| `JWT_PUBLIC_KEY` | obrigatória | chave pública RS256 do `identity_api` |
| `GATEWAY_BIND_IP` | `127.0.0.1` | interface do host publicada pelo gateway |
| `TENANT_AGENT_GRPC_TARGET` | vazio | override de destino (`host:porta`) |
| `TENANT_AGENT_GRPC_PORT` | `50053` | porta quando o host vem de `application_instances` |
| `TENANT_AGENT_GRPC_TIMEOUT_SECONDS` | `5` | timeout do `SyncRule` |
| `TENANT_AGENT_GRPC_ALLOW_INSECURE` | `false` | permite token de serviço em canal plaintext; default falha fechado |
| `TENANT_AGENT_SERVICE_TOKEN` | vazio | metadado `authorization: Bearer ...` opcional (só com TLS ou allow-insecure explícito) |
| `RULE_SYNC_WORKER_ENABLED` | `true` | liga o loop de retry |
| `RULE_SYNC_INTERVAL_SECONDS` | `30` | intervalo do loop |
| `RULE_SYNC_MAX_ATTEMPTS` | `5` | tentativas antes de `failed` |
| `RULE_SYNC_BACKOFF_SECONDS` | `10` | base do backoff |
| `RULE_SYNC_BACKOFF_MAX_SECONDS` | `3600` | teto do backoff |
| `RULE_SYNC_CLAIM_TTL_SECONDS` | `30` | janela do claim atômico POST × worker |

`JWT_PUBLIC_KEY` fica em `linx_core/controle_api.env` (não no `.env`
compartilhado), espelhando o `identity_api.env`. O `.env.example` documenta
como derivar a pública da privada existente.

## Arquivos previstos

- `linx_core/services/controle_api/`
  - `pyproject.toml`, `Dockerfile`, `docker-entrypoint.sh`, `alembic.ini`
  - `migrations/env.py`, `migrations/script.py.mako`, `migrations/versions/...`
  - `src/controle_api/{__init__,main,config,auth,models,schemas,grpc_client,sync}.py`
  - `src/controle_api/routes/{__init__,rules}.py`
  - `tests/...`
- `linx_core/shared/src/linx_shared/auth.py` + testes (decode JWT puro)
- `linx_core/shared/pyproject.toml` (dependência `pyjwt[crypto]`; lock)
- `linx_core/gateway/nginx.conf`
- `linx_core/docker-compose.yml` (serviço `controle_api`, gateway, porta do
  `identity_api`, rede `linx-network` no gateway)
- `linx_core/.env.example`, `linx_core/controle_api.env.example`
- `.github/workflows/backend-ci.yml` (matriz, install, migrations, testes)
- `client/docker-compose.yml` (rede `linx-network` no `frontend`)
- `client/.env.example` e `client/README.md` (`BACKEND_URL` para o gateway)
- `linx_core/README.md` e `docs/comunicacao_entre_servicos.md` (serviço,
  porta 8000 e roteamento)
- esta spec

## Critérios de aceite e verificação

- [ ] `docker compose` sobe `controle_api` e o gateway; `/api/v1/auth` e
      `/api/v1/rules` são atendidos por serviços distintos (verificável pelo
      header `X-Routed-To` e pelos logs), inclusive quando a chamada vem do
      browser através do `frontend` (`BACKEND_URL=http://gateway:8000`).
- [ ] `POST /api/v1/rules` com JWT válido persiste a regra no PostgreSQL com
      `tenant_id`/`application_id`.
- [ ] `SyncRule` é enviado ao destino resolvido; teste de integração com
      servidor gRPC fake confirma o payload.
- [ ] Falha de gRPC ou `Ack.ok=false` mantém a regra persistida, grava
      erro/tentativa e o loop de retry reenvia; teste cobre sucesso na
      retentativa e esgotamento.
- [ ] JWT inválido/expirado/sem `type=access` retorna `401`; nenhuma consulta
      às tabelas de usuário é feita.
- [ ] `pytest`, `black --check`, `isort --check`, `flake8` e `mypy` verdes no
      pacote novo e no `shared`.
- [ ] **Pendente da #98:** ver a regra no log/banco do tenant real. Até lá, o
      E2E usa servidor fake e o PR declara a dependência.

## Limitações conhecidas / riscos

- **#98 aberta:** não existe receptor `SyncRule` no tenant. O E2E real não
  fecha nesta PR; o emissor, o retry e o contrato são verificados com fake.
- **Destino do tenant:** `application_instances.host` não é preenchido pelo
  provisioner atual e `port` é HTTP. A porta gRPC e o provisionamento do
  endpoint precisam ser definidos na #98; até lá o retry registra
  `tenant agent endpoint unavailable`.
- **At-least-once:** uma falha ao commitar o estado `synced` após um gRPC
  bem-sucedido provoca reenvio. O receptor deve ser idempotente por `rule.id`.
- **Autorização por tenant:** o JWT não carrega `tenant_id`; qualquer access
  token válido pode criar regra para qualquer aplicação. RBAC por tenant é
  dívida separada (não há tabela de usuário no `controle_api`).
- **Sem TLS no canal SaaS → tenant:** definido na #98; token de serviço
  opcional por metadado já fica configurável.

## O que fica para o builder

- Nomes exatos dos módulos e assinaturas internas.
- Estratégia de teste do loop (chamar a função de um ciclo em vez de esperar o
  intervalo).
- Formato do log estruturado e mensagens.
- Ajustes de estilo/linha (black/isort) e detalhes do Dockerfile.
- Conteúdo exato do README e do exemplo de `.env`.
