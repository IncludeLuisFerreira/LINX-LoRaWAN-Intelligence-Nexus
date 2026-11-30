# Design — #247: padronizar casing de status + CHECK de porta em application_instances

**Data:** 2026-11-27
**Issue:** #247 — `chore(shared): padronizar casing de status e CHECK de faixa de porta em application_instances`

## Intent e porquê

Follow-up de revisão da PR #245 (tabela `application_instances`, issue #59).
Três itens Minor que não bloquearam o merge, mas ferem a consistência do
schema:

1. `application_instances.status` usa UPPERCASE (`PENDING`, `PROVISIONING`,
   `RUNNING`, `ERROR`) enquanto `jobs.status` usa lowercase (`pending`,
   `running`, `succeeded`, `failed`). Duas convenções para o mesmo conceito.
2. `application_instances.port` aceita qualquer inteiro (inclusive 0 ou
   negativo) — um provisioner defeituoso grava porta inválida sem recusa.
3. Não há `relationship()` entre `Application` e `ApplicationInstance` com
   `passive_deletes=True`; após cascade-delete, `session.get()` pode devolver
   objeto obsoleto em memória.

## Goals / non-goals / anti-goals

- **Goal:** política única de casing documentada e aplicada; `status` alinhado
  nos dois models.
- **Goal:** `CHECK` de faixa de `port` no ORM e na migration, com teste de
  violação.
- **Goal:** item 3 registrado como restrição em #60/#106.
- **Non-goal:** criar `relationship()` com `passive_deletes` agora (fica para
  #60/#106, conforme o próprio item 3).
- **Anti-goal:** quebrar o endpoint `GET /status` ou o badge do frontend num
  merge intermediário.

## Abordagens

- **A — lowercase tudo (escolhida).** Alinha `application_instances` ao `jobs`
  (que já tem `JobStatus` StrEnum lowercase maduro). Menor superfície backend;
  custo: frontend muda junto (mesmos 4 valores, só lowercase).
- **B — uppercase tudo.** Alinharia `jobs` ao `application_instances`: blast
  radius grande (enum, índice parcial, CHECK, reaper, processor, outbox, todos
  os testes de jobs). Rejeitada.
- **C — casing duplo (mapa na borda).** Duas representações do mesmo fato,
  fere a "política única". Rejeitada.

Escolha: **A**, com **frontend no mesmo PR** (badge não quebra entre merges).

## Política de casing (documentada)

Valores de status de `jobs` e `application_instances` em **lowercase**,
persistidos e expostos na API. Enum/tuplas são a única fonte de verdade; os
literais UPPERCASE desaparecem do código.

## O que muda

### `application_instances` (shared)

- `application_instance.py`:
  - `APPLICATION_INSTANCE_STATUSES` → `("pending", "provisioning", "running", "error")`.
  - `status`: `default="pending"`, `server_default="pending"`.
  - `CheckConstraint` → `status IN ('pending','provisioning','running','error')`.
  - Novo `CheckConstraint` em `port`: `port IS NULL OR (port BETWEEN 1 AND 65535)`
    (port é nullable — sem o `IS NULL` o CHECK recusa a coluna vazia).
- `schemas/application.py`: `ApplicationStatusValue` → Literal lowercase.

### `jobs_worker` (escritor)

- `processor.py`: literais `"PROVISIONING"`/`"RUNNING"`/`"ERROR"` → lowercase
  (`_mark_instance` em `:175,177,261,284,357`). Referenciar
  `APPLICATION_INSTANCE_STATUSES` quando conveniente, sem criar enum novo.

### `identity_api`

- `routes/application_status.py`: `cast(ApplicationStatusValue, ...)` continua
  válido (só o Literal mudou).

### Migration (identity_api)

- Nova migration `add_application_instances_status_lowercase_and_port_check`:
  1. `UPDATE application_instances SET status = lower(status)` (idempotente).
  2. Drop + recria `ck_application_instances_status` com valores lowercase.
  3. Altera `server_default` de `status` para `'pending'`.
  4. Adiciona `ck_application_instances_port` (`port IS NULL OR port BETWEEN 1 AND 65535`).
  - Downgrade reverte CHECK/default (dados ficam lowercase; sem migração
    reversa de casing — aceitável, anotar no docstring).

### Frontend (mesmo PR)

- `services/app.ts:13-18`: `PROVISIONING_STATUS_VALUES` → lowercase.
- `useProvisioningStatus.ts:84`: stop conditions `RUNNING`/`ERROR` → lowercase.
- `ProvisioningStatus.tsx:13-30`: chaves de `STATUS_CONFIG` → lowercase
  (labels continuam em português).
- `mocks/handlers.ts:92-117`: sequência/override → lowercase.
- Testes frontend correspondentes (`useProvisioningStatus.test.tsx`,
  `app.test.ts` se houver) atualizados.

### Documentação

- Nota da política de casing no módulo `application_instance.py` (ou no
  `linx_shared/models/__init__.py`) como fonte de verdade.
- Item 3: comentário registrado em #60 e #106 (via gh), sem código.

## Critérios de aceite

- `status` lowercase persistido e exposto, nos dois models; política documentada.
- Migration aplica `lower()` nos dados existentes e recria CHECK/default.
- `CHECK` de `port` presente no ORM + migration, com teste de violação
  (inserir `port=0` e `port=65536` → `IntegrityError`).
- Frontend reflete lowercase; badge funciona.
- `pytest` shared + identity_api + jobs_worker + `npm run test` frontend;
  `alembic check` limpo.

## O que fica para o builder

Nome exato da migration, ordem dos passos do downgrade, pontos de teste por
arquivo, e se `processor.py` referencia a tupla ou repete literais lowercase.
