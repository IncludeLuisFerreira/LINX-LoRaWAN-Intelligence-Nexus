# Design — #235: separar credencial do gRPC do docker_provisioner

**Data:** 2026-11-27
**Issue:** #235 — `security(jobs): separar credencial do gRPC do docker_provisioner da injetada no container do tenant`

## Intent e porquê

O mesmo `SERVICE_TOKEN` autentica três fronteiras de confiança:

1. gRPC `docker_provisioner` (`authorization: Bearer`) — `server.py:authorize`;
2. injetado no container do tenant — `docker_service.py:424`;
3. REST `identity_api` (`X-Service-Token`) — `security.py:verify_service_token`.

Um tenant comprometido lê o `SERVICE_TOKEN` do próprio ambiente e, se alcançar
`docker_provisioner:50052`, usa a mesma credencial para invocar provisionamento
(movimento lateral). Hoje o risco é mitigado por rede (container em bridge
por-app, porta só `expose`), mas o cheiro precisa sumir antes de expor o
provisioner a mais consumidores.

## Goals / non-goals / anti-goals

- **Goal:** container de tenant comprometido não consegue usar a credencial que
  recebe para chamar `docker_provisioner`.
- **Goal:** config e testes refletem a separação; nenhum segredo real em
  `.env.example`.
- **Non-goal:** renomear o token do tenant (`TENANT_APP_TOKEN`) — fica para
  outra issue. Nesta entrega o container do tenant continua recebendo
  `SERVICE_TOKEN`; apenas deixa de autorizar o gRPC.
- **Non-goal:** TLS/mTLS no gRPC, segmentação de rede no Compose.
- **Anti-goal:** quebrar o deprovisionamento do `identity_api` no DELETE ou o
  provisionamento do `jobs_worker`.

## Abordagens

- **A — credencial separada (escolhida).** Novo segredo
  `PROVISIONER_SERVICE_TOKEN` só para o gRPC. Copia o precedente
  `AGENT_SERVICE_TOKEN` (`agent_bridge/config.py:8`, `server.py:91`).
- **B — segmentação de rede.** Não remove o segredo compartilhado; já é quase
  verdade hoje. Complemento defensivo, não substituto.
- **C — documentar.** Adia o risco real; mais fraco.

Escolha: **A**.

## O que muda (como decidido)

### Novo segredo

`PROVISIONER_SERVICE_TOKEN`: mínimo 32 chars, sem placeholder conhecido
(`change-me-in-production`, etc.), via `require_secret`/guarda equivalente.

### `docker_provisioner`

- `config.py`: campo `provisioner_service_token: str = ""`.
- `server.py`:
  - `authorize` valida contra `settings.provisioner_service_token` (não mais
    `service_token`);
  - `ensure_service_token` passa a validar **ambos** — `service_token`
    (continua sendo injetado no tenant) e `provisioner_service_token`.
- `docker_service.py`: **inalterado** — injeção no container segue com
  `service_token` (`SERVICE_TOKEN`).

### `jobs_worker`

- `config.py`: campo `provisioner_service_token` + validador `require_secret`.
- `handlers/provision_application.py:54`: `service_token=settings.provisioner_service_token`.
- Remove a exigência de `SERVICE_TOKEN` no worker (não usa mais; era só para o
  gRPC).

### `identity_api`

- `config.py`: campo `provisioner_service_token` + validador `require_secret`.
- `dependencies.py:54`: `service_token=settings.provisioner_service_token`.
- `security.py`: **inalterado** — REST segue com `service_token`.

### Infra/config

- `docker-compose.yml`: adicionar `PROVISIONER_SERVICE_TOKEN` a
  `docker_provisioner`, `identity_api` e `jobs_worker`; remover `SERVICE_TOKEN`
  do `jobs_worker`.
- `.env.example`: adicionar `PROVISIONER_SERVICE_TOKEN=<placeholder>`.
- `infra/kubernetes/linx-secrets.example.env`: adicionar o novo segredo.
- READMEs (`linx_core/README.md`, raiz) e `proto/README.md` (tabela de auth).

### Testes

- `docker_provisioner/tests/test_server.py` + `conftest.py`: `authorize` agora
  rejeita `SERVICE_TOKEN` e aceita `PROVISIONER_SERVICE_TOKEN`; `ensure_*`
  valida ambos.
- `jobs_worker/tests/conftest.py` + `test_startup_config.py`: env nova;
  `test_startup_config` exige `PROVISIONER_SERVICE_TOKEN`.
- `identity_api/tests`: client de deprovision usa o token novo.
- `shared/tests/test_docker_provisioner_client.py`: assinatura do client
  inalterada (param `service_token` é só o valor passado); sem mudança de
  contrato.

## Critérios de aceite

- Container de tenant comprometido (tem só `SERVICE_TOKEN`) não autentica o
  gRPC `docker_provisioner` — `authorize` exige `PROVISIONER_SERVICE_TOKEN`.
- `.env.example` só com placeholder; nenhum segredo real.
- `jobs_worker` e `identity_api` continuam provisionando/deprovisionando com o
  token novo.

## O que fica para o builder

Nomes exatos de campo/env, ordem dos validadores, pontos de teste por arquivo.
