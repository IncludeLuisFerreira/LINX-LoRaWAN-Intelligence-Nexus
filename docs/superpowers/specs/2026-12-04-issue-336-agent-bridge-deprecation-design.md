# Issue #336 — deprecar `agent_bridge`, migrar `ReportViolation` e renomear `controle_api` para `control_api`

## Intenção

Encerrar o `agent_bridge` como serviço de runtime e mover o único RPC que
ainda precisa existir (`ReportViolation`) para o serviço de plano de controle.
Na mesma entrega, o serviço de plano de controle passa a se chamar
**`control_api`** (nome em inglês), sem compartilhar modelos, migrations ou
lógica de domínio com o `identity_api`.

O `identity_api` continua sendo **Identity & Access apenas**: autenticação
JWT/OAuth2, RBAC, usuários, convites e criptografia de credenciais. Regras,
alertas e violações pertencem ao `control_api`.

O contrato gRPC `proto/linx_agent.proto` e os stubs
`linx_shared.grpc.linx_agent_pb2` / `linx_agent_pb2_grpc` **não** são
depreciados nem removidos: `#90` e `#98` continuam usando `SyncRule`, e `#95`
passa a usar `ReportViolation` no novo host.

## Contexto verificado no branch atual

- `HEAD` é `c90589b` (`#90`), branch `develop`, working tree limpo.
- `#90` já criou `linx_core/services/controle_api/` com `Rule`, migration
  `0001`, `POST /api/v1/rules`, cliente `SyncRule` e retry durável. Não existe
  servidor gRPC nesse serviço.
- `#93` (tabela `alerts`) **não está implementada**: não há model, migration
  nem tabela.
- `#95` (envio de `ReportViolation` pelo tenant) **não está implementada**.
- `#98` (receptor `SyncRule` no tenant) **não está implementada**.
- `#335` (ADR da fronteira `identity_api` × `saas_api`) **não está
  implementada**; `docs/adr/` só tem `0001-app-key-at-rest.md`.
- `agent_bridge` ainda existe: `GetAppConfig` devolve `db_password`,
  `ReportViolation` é placeholder e o Compose publica `50051:50051`.
- `client_agent` só usa gRPC para `check_connectivity` no `/health`; não há
  chamador de produção de `GetAppConfig`.
- Kubernetes tem `agent-bridge.yaml`; **não** tem manifest do serviço de
  controle.
- `docs/superpowers/specs/` e `plans/` são registros históricos; não serão
  reescritos. A documentação viva passa a usar `control_api`.

## Objetivos

1. Renomear o serviço `controle_api` para `control_api` em código, Compose,
   gateway, CI, migrations, envs e documentação viva.
2. Implementar `ReportViolation` no `control_api`, com persistência de
   violação e criação de alerta conforme `#93`.
3. Preservar o contrato e o comportamento esperado por `#90`, `#95` e `#98`.
4. Remover o `agent_bridge` e todas as referências de runtime.
5. Remover o cliente gRPC e o indicador `saas_grpc` do `client_agent`.
6. Fechar os resíduos de segurança da `#207`: sem `50051` publicada, sem
   `db_password` em RPC, sem `AGENT_SERVICE_TOKEN` em runtime.
7. Adicionar testes de integração do RPC no novo host e manter os testes/lint
   dos pacotes afetados verdes.

## Não-objetivos

- Implementar o cliente `ReportViolation` no tenant (`#95`) ou o receptor
  `SyncRule` (`#98`) além do necessário para o contrato.
- Implementar o motor de regras (`#94`), downlink ou a tela de alertas (`#87`).
- Refatorar a tabela `alerts` além do schema mínimo da `#93`.
- Remover `proto/linx_agent.proto` ou os stubs de `linx_shared`.
- Mover routers de tenant/application/device/job do `identity_api` (`#334`).
- Criar manifest Kubernetes do `control_api` nesta PR; o gap será registrado.
- Reescrever documentos históricos de `docs/superpowers/`.

## Anti-objetivos

- Fazer o `identity_api` importar `control_api` ou vice-versa.
- Colocar `Alert`, `Rule` ou `ReportViolation` em `linx_shared.models`.
- Publicar a porta gRPC no host.
- Reintroduzir `AGENT_SERVICE_TOKEN` ou um token administrativo amplo no
  tenant.
- Quebrar bancos já migrados pelo `#90` ao renomear a version table do
  Alembic.

## Abordagens consideradas

### A — `ReportViolation` dentro do `control_api` (escolhida)

O `control_api` já é o serviço canônico de plano de controle criado pela
`#90`. O servidor gRPC sobe no lifespan do FastAPI, em porta interna, e o
`ReportViolation` persiste `Alert` no schema do próprio `control_api`.

Prós: menor número de processos/containers, reutiliza config e banco do
`control_api`, mantém `identity_api` intocado, e o contrato compartilhado
continua único.

Contras: HTTP e gRPC compartilham o mesmo processo; um crash do processo
derruba os dois. Aceitável para o estágio atual e para o volume de alertas.

### B — criar `saas_api` separado agora

Prós: alinhamento nominal com a fronteira futura da `#335`.

Contras: a `#335` ainda não decidiu a fronteira; criar um terceiro serviço
antes do ADR duplica deploy, CI, config e migrations. O `#90` já fixou
`controle_api` como nome canônico.

### C — duas PRs, mantendo `agent_bridge` por uma release

Prós: menor risco de rollback.

Contras: o critério “sem referência de runtime” só fecharia na segunda PR e
não há consumidor de produção que justifique a convivência. A `#336` permite
PR(s), mas a abordagem A cabe em uma PR revisável.

## Decisões

### 1. Nome: `control_api`

- Diretório: `linx_core/services/control_api/`
- Pacote Python: `control_api`
- Projeto Poetry: `control-api`
- Serviço Compose: `control_api`
- Upstream do gateway: `control_api`
- Env file: `linx_core/control_api.env.example` (local: `control_api.env`)
- CI: `services/control_api` na matrix e no install
- Documentação viva: `control_api`

O rename é mecânico, mas inclui a version table do Alembic
(`alembic_version_controle_api` → `alembic_version_control_api`). Para não
quebrar bancos já migrados, `migrations/env.py` faz uma renomeação
idempotente da tabela legada antes de configurar o contexto Alembic:

- se só a tabela legada existe, `ALTER TABLE ... RENAME TO ...`;
- se só a nova existe, segue normal;
- se as duas existem, falha com erro explícito.

O cutover é **one-way**. Rollback para a imagem antiga exige renomear a
version table de volta antes do deploy:

```sql
ALTER TABLE alembic_version_control_api
  RENAME TO alembic_version_controle_api;
```

O procedimento vai no PR/README. Não há suporte dual-table: manter as duas
tabelas exigiria duas versões de código lendo fontes diferentes e aumentaria
o risco de migration duplicada.

Documentos históricos (`docs/superpowers/specs|plans`) permanecem com o nome
antigo; a documentação viva e o código usam `control_api`.

### 2. Host do `ReportViolation`

- Servidor gRPC no `control_api`, iniciado no lifespan do FastAPI quando
  `GRPC_ENABLED=true` (default).
- Bind `GRPC_HOST:GRPC_PORT` (default `0.0.0.0:50051`).
- Compose usa `expose: ["8000", "50051"]`; **nunca** `ports: "50051:50051"`.
- O serviço implementa apenas `ReportViolation`; os demais RPCs do contrato
  permanecem `UNIMPLEMENTED` no host (o `GetAppConfig` deixa de existir).
- `SYNC RULE` continua sendo emitido pelo `control_api` (cliente) para o
  tenant (`#98`); não é hospedado no `control_api`.

### 3. Autenticação do RPC

- Token dedicado `AGENT_REPORT_TOKEN`, Bearer no metadado
  `authorization: Bearer <token>`.
- Distinto de `SERVICE_TOKEN`, `TENANT_AGENT_SERVICE_TOKEN` e
  `PROVISIONER_SERVICE_TOKEN`; mínimo 32 caracteres; placeholders rejeitados.
- **Obrigatório no startup quando `GRPC_ENABLED=true`**: o processo falha
  rápido se o token estiver ausente, curto ou for placeholder. Testes e CI
  fornecem um token válido; o servicer também revalida por chamada (defesa em
  profundidade).
- Falha fechada: sem token configurado ou token errado → `UNAUTHENTICATED`,
  sem vazar o valor esperado.
- mTLS opcional com os mesmos `GRPC_*` do servidor; configuração parcial
  aborta o startup. O Compose de dev pode operar sem mTLS, mas o token é
  obrigatório.
- O `AGENT_REPORT_TOKEN` é o único segredo novo; `AGENT_SERVICE_TOKEN` sai de
  todos os arquivos rastreados e do runtime.

> A injeção do `AGENT_REPORT_TOKEN` no container do tenant e a rota de rede
> tenant → `control_api` ficam para `#95`/`#98`. O servidor desta PR já nasce
> com o contrato e a autenticação definidos; a limitação de rede está
> registrada em “Riscos”.

### 4. Persistência do alerta (`#93`)

Model `Alert` em `control_api/models.py` (não em `linx_shared.models`):

| Coluna         | Tipo              | Regra                                      |
| -------------- | ----------------- | ------------------------------------------ |
| `id`           | `UUID`            | PK; recebe o `violation_id` do RPC         |
| `rule_id`      | `UUID`            | FK `rule.id`, `ON DELETE CASCADE`          |
| `dev_eui`      | `String(16)`      | obrigatório                                |
| `triggered_at` | `DateTime(tz)`    | `now(timezone.utc)` no servidor            |
| `message`      | `Text`            | obrigatório; fallback derivado da regra    |
| `notified`     | `Boolean`         | `NOT NULL`, default `false`                |

Índices em `rule_id` e `triggered_at`. Migration
`0002_create_alert_table.py` com `down_revision = "a1b2c3d4e5f6"`.

Comportamento do servicer:

1. Valida `rule_id` e `violation_id` como UUID; `dev_eui` não vazio e
   `len <= 16`; `message` pode ser vazio e recebe fallback
   `"<sensor_field> <operator> <threshold>"`.
2. Se já existe `Alert` com `id == violation_id`, retorna `Ack(ok=True)` sem
   duplicar (idempotência para retry do `#95`).
3. Se a regra não existe, retorna `Ack(ok=False, error="rule not found")`.
4. Erro de banco → `UNAVAILABLE`; não vaza SQL, credencial ou `db_password`.
5. Sucesso → `Ack(ok=True)`.

A migration `0002` fecha o schema mínimo da `#93`; a issue pode ser
referenciada como dependência atendida, mas a decisão de fechá-la fica com o
responsável.

### 5. `client_agent` sem gRPC

- `GET /health` deixa de depender de serviço externo: retorna
  `{"status": "ok"}` com `X-Service-Token` obrigatório.
- Remover `SaasGrpcClient`, `TenantRuntimeConfig`, cache TTL,
  `SAAS_GRPC_HOST`, `GRPC_TIMEOUT_SECONDS`, `CONFIG_CACHE_TTL_SECONDS` e os
  caminhos `GRPC_CLIENT_CERT_PATH`/`GRPC_CLIENT_KEY_PATH`/`GRPC_CA_CERT_PATH`
  do cliente.
- Remover `src/agent/grpc_client.py`, `tests/test_grpc_client.py`, dependências
  `linx-shared`, `grpcio`, `protobuf` e os stubs de tipo.
- `JWT_PUBLIC_KEY` e `SERVICE_TOKEN` permanecem.
- Atualizar `middleware/README.md`, `middleware/services/client_agent/README.md`
  e `.env.example`.

### 6. Remoção do `agent_bridge`

- Remover `linx_core/services/agent_bridge/`.
- Remover o serviço do `linx_core/docker-compose.yml` e comentários.
- Remover `infra/kubernetes/base/agent-bridge.yaml` e a entrada no
  `kustomization.yaml`; remover a imagem do overlay ECR.
- Remover `services/agent_bridge` da matrix/install do
  `.github/workflows/backend-ci.yml`.
- Remover `.github/workflows/publish-agent-bridge-image.yml`.
- Atualizar `linx_core/scripts/run.sh` para subir `control_api` no lugar do
  `agent_bridge`:
  - `identity_api` continua em `:8000`; `control_api` sobe em `:8002` no modo
    host (no Compose ambos usam `:8000` internamente);
  - `control_api.env` é carregado apenas no subshell do `control_api`, para
    não expor `JWT_PUBLIC_KEY`/`AGENT_REPORT_TOKEN` aos demais processos;
  - se `control_api.env` não existir, o script falha com mensagem
    instruindo `cp control_api.env.example control_api.env`;
  - `GRPC_HOST=127.0.0.1`/`GRPC_PORT=50051` são explícitos no subshell do
    `control_api`; o `docker_provisioner` continua com `:50052`.
- Atualizar `linx_core/pyproject.toml` (descrição e task `test`).
- Atualizar `Makefile`, `README.md`, `linx_core/README.md`,
  `docs/index.md`, `docs/estrutura_de_pastas/estrutura.md`,
  `docs/comunicacao_entre_servicos.md`, `PRD_PLATAFORMA_IOT.md`,
  `client/README.md`, `middleware/README.md`,
  `middleware/services/client_agent/README.md` e
  `infra/kubernetes/README.md`.
- Remover `AGENT_SERVICE_TOKEN` de `.env.example`,
  `infra/kubernetes/linx-secrets.example.env` e
  `tests/integration/telemetry/test.env`; limpar `.env` locais não
  rastreados.
- Atualizar `scripts/gen-grpc-certs.sh`: host default `control_api`, SANs
  `control_api`/`control-api`/`localhost`/`127.0.0.1`, cliente default
  `linx-tenant-agent`.

### 7. Contrato compartilhado

- `proto/linx_agent.proto` e stubs `linx_shared.grpc` intocados.
- `proto/README.md` passa a documentar:
  - `GetAppConfig`/`agent_bridge` **depreciados em 2026-12-04**, substituídos
    por `control_api`; nenhum host devolve `db_password`;
  - `SyncRule` continua emitido pelo `control_api` para o tenant (`#98`);
  - `ReportViolation` é hospedado pelo `control_api` (`#95`).
- Testes de contrato em `linx_core/shared/tests/test_grpc_contract.py`
  continuam passando.

### 8. Ordem de rollout

O `client_agent` novo não chama `agent_bridge`, mas instâncias antigas ainda
chamam `check_connectivity` no `/health`. Em qualquer ambiente com agentes
antigos, a ordem é:

1. publicar/redeployar o `client_agent` novo (health local, sem gRPC);
2. confirmar que nenhuma instância antiga está rodando;
3. remover o `agent_bridge` (Compose/K8s) e só então subir o `control_api`.

Não haverá flag de compatibilidade nem retenção temporária do
`agent_bridge` no código: a PR remove o serviço, e o runbook do PR exige o
rollout client-first. Um ambiente que remover o `agent_bridge` antes do
`client_agent` verá `/health` `503` nas instâncias antigas até o redeploy.

## Estrutura esperada do `control_api`

```text
linx_core/services/control_api/
├── Dockerfile
├── docker-entrypoint.sh
├── alembic.ini
├── migrations/
│   ├── env.py
│   └── versions/
│       ├── 0001_create_rule_table.py
│       └── 0002_create_alert_table.py
├── pyproject.toml
├── src/control_api/
│   ├── __init__.py
│   ├── auth.py
│   ├── config.py
│   ├── dependencies.py
│   ├── grpc_client.py       # SyncRule (emissor)
│   ├── grpc_server.py       # ReportViolation (servidor) — novo
│   ├── main.py              # lifespan sobe/derruba o gRPC
│   ├── models.py            # Rule + Alert
│   ├── routes/rules.py
│   ├── schemas.py
│   └── sync.py
└── tests/
    ├── conftest.py
    ├── test_alert_model.py          # novo
    ├── test_report_violation_grpc.py # novo
    ├── test_auth.py
    ├── test_health.py
    ├── test_main.py
    ├── test_rule_model.py
    ├── test_rules.py
    ├── test_schemas.py
    ├── test_sync.py
    └── test_grpc_client.py
```

## Segurança

- `50051` é `expose` no Compose, nunca `ports`.
- `GetAppConfig` não é implementado no `control_api`; nenhum RPC devolve
  `db_password` do plano de controle.
- `AGENT_REPORT_TOKEN` é o único token do novo RPC; `AGENT_SERVICE_TOKEN` é
  removido.
- Comparação de token em tempo constante; logs não registram token nem
  credencial de banco.
- mTLS opcional no canal tenant → `control_api`; quando configurado, exige
  CA, certificado e chave juntos.
- **Dev/Compose:** os caminhos `GRPC_CA_CERT_PATH`, `GRPC_CERT_CHAIN_PATH` e
  `GRPC_PRIVATE_KEY_PATH` ficam vazios/comentados no `.env.example`; um
  `docker compose up` limpo sobe sem mTLS e usa o `AGENT_REPORT_TOKEN` como
  barreira. Produção define os três caminhos e monta os certificados no
  container. Isso evita o abort de startup por arquivos de cert ausentes
  num clone novo.
- `dev_eui`/`rule_id`/`violation_id` validados antes de persistir; erro de
  banco não vaza detalhe.

## Testes e validação

### `control_api`

- `ReportViolation` com servidor gRPC real em `127.0.0.1:0`:
  - sucesso persiste `Alert` com `rule_id`, `dev_eui`, `message`,
    `triggered_at`, `notified=false`;
  - retry com o mesmo `violation_id` não duplica;
  - regra inexistente → `Ack(ok=False)`;
  - UUID inválido / `dev_eui` vazio ou > 16 → `Ack(ok=False)`;
  - token ausente/errado → `UNAUTHENTICATED`;
  - `GetAppConfig` → `UNIMPLEMENTED` (prova que não há `db_password`).
- `Alert` model/migration e `control_api` health/rotas existentes.
- `client_agent`: `/health` local, token obrigatório, config sem campos gRPC.
- `shared`: contrato gRPC e config continuam verdes.
- Lint/typecheck: `black --check`, `isort --check-only`, `flake8`, `mypy`,
  `pytest --cov` nos pacotes afetados.

### Comandos de referência

```bash
# control_api
poetry -C linx_core/services/control_api run pytest -q
poetry -C linx_core/services/control_api run black --check src tests
poetry -C linx_core/services/control_api run isort --check-only src tests
poetry -C linx_core/services/control_api run flake8 src tests
poetry -C linx_core/services/control_api run mypy src tests

# client_agent
poetry -C middleware/services/client_agent run pytest -q
poetry -C middleware/services/client_agent run black --check src tests
poetry -C middleware/services/client_agent run isort --check-only src tests
poetry -C middleware/services/client_agent run flake8 src tests
poetry -C middleware/services/client_agent run mypy src tests

# contrato compartilhado
poetry -C linx_core/shared run pytest -q

# infra
kubectl kustomize infra/kubernetes >/dev/null
docker compose -f linx_core/docker-compose.yml config >/dev/null

# resíduos (documentação histórica é exceção)
grep -rn "agent_bridge\|agent-bridge" --exclude-dir=.git --exclude-dir=.venv \
  --exclude-dir=__pycache__ --exclude-dir=superpowers .
grep -rn "50051:50051" --exclude-dir=.git --exclude-dir=.venv .
grep -rn "AGENT_SERVICE_TOKEN" --exclude-dir=.git --exclude-dir=.venv \
  --exclude-dir=__pycache__ --exclude-dir=superpowers .
grep -rn "db_password" linx_core/services/control_api/src
```

## Riscos e limitações conhecidas

- **`#95`/`#98` abertas:** não há cliente `ReportViolation` nem receptor
  `SyncRule`. O E2E real tenant → `control_api` não fecha nesta PR; o RPC é
  validado com servidor gRPC real e banco de teste.
- **Rede do tenant:** containers provisionados vivem em
  `linx-app-<app_id>` e não têm rota para `linx-network`/`control_api`. A
  conectividade e a injeção do `AGENT_REPORT_TOKEN` no tenant ficam para
  `#95`/`#98`; o servidor e o contrato já estão prontos.
- **Kubernetes:** não existe manifest do `control_api`. Remover o
  `agent-bridge` deixa o cluster sem host gRPC de plano de controle até uma
  issue de deploy do `control_api`. O gap será registrado no PR.
- **Rename do Alembic:** a renomeação da version table é feita em
  `migrations/env.py`; bancos com as duas tabelas falham explicitamente.
- **Documentos históricos:** `docs/superpowers/specs|plans` mantêm
  `controle_api`/`agent_bridge` como registro; os greps de resíduo excluem
  `superpowers`.
- **`#335` aberta:** o ADR da fronteira `identity_api` × `control_api` ainda
  não existe; esta PR não antecipa a decisão de `saas_api`.

## Calls feitos após o builder check

1. **Token no startup:** `AGENT_REPORT_TOKEN` é exigido no boot quando
   `GRPC_ENABLED=true`; testes/CI fornecem valor válido e o RPC revalida por
   chamada. A validação de “distinto” cobre `SERVICE_TOKEN`,
   `TENANT_AGENT_SERVICE_TOKEN` e `PROVISIONER_SERVICE_TOKEN` quando
   presentes.
2. **`run.sh`:** `control_api` em `:8002` no modo host, com
   `control_api.env` carregado só no subshell do serviço e guarda explícita
   se o arquivo não existir.
3. **Rollout:** client `client_agent` primeiro; só depois remover
   `agent_bridge`. Sem flag de compatibilidade; runbook no PR.
4. **Alembic:** cutover one-way da version table, com SQL de rollback
   documentado; sem suporte dual-table.
5. **mTLS em dev:** `.env.example` deixa os caminhos de cert vazios; Compose
   sobe sem mTLS e usa `AGENT_REPORT_TOKEN`. Produção monta os certs e define
   os três caminhos.

## O que fica para o builder

- Nomes exatos de funções/classes internas do `grpc_server.py` e do helper de
  rename da version table.
- Estratégia de fixture para o teste de integração do RPC com sessão de banco
  compartilhada.
- Texto final dos READMEs e do bloco de depreciação.
- Ajustes de formatação (black/isort) e linha.
- Ordem exata dos commits e divisão em commits temáticos.

## Critérios de aceite mapeados

| Critério da #336 | Como fecha |
| --- | --- |
| `agent_bridge` depreciado com substituto e data | `proto/README.md`, `docs/comunicacao_entre_servicos.md`, `linx_core/README.md` com “depreciado em 2026-12-04; substituído por `control_api`” |
| `ReportViolation` atendido por `control_api` | `control_api/grpc_server.py` + `Alert` + migration `0002` + teste de integração |
| `client_agent` não depende de `agent_bridge` | `/health` local; cliente gRPC removido |
| Sem referência de runtime a `agent_bridge` | remoção de serviço, Compose, K8s, CI, `run.sh`, `pyproject.toml` |
| Contrato e stubs preservados | `proto/linx_agent.proto` e `linx_shared.grpc` intocados; testes de contrato verdes |
| Nenhum RPC devolve `db_password` | `GetAppConfig` não implementado; teste `UNIMPLEMENTED` |
| `50051` não publicada | `expose` no Compose; K8s sem Service publicado; grep `50051:50051` limpo |
| Testes e lint passam | comandos acima |
| PR referencia a issue | branch `refactor/336-agent-bridge-deprecation`, PR com `#336` e dependências |
