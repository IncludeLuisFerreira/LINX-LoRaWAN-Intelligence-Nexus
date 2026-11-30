# Padronizar casing de status + CHECK de porta — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `application_instances.status` passa a lowercase (alinhado a `jobs.status`), ganha `CHECK` de faixa de `port`, e o frontend reflete o casing — sem quebrar o badge entre merges.

**Architecture:** Fonte única de verdade: tupla `APPLICATION_INSTANCE_STATUSES` (shared). Migration normaliza dados existentes (`lower()`), recria CHECK/default e adiciona CHECK de porta. `jobs_worker` grava lowercase; `identity_api` só tem o Literal alterado; frontend troca os 4 valores UPPERCASE por lowercase.

**Tech Stack:** Python 3.12, SQLAlchemy 2.x, Alembic, FastAPI, React/TS (vitest), pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-issue-247-status-casing-port-check-design.md`

## Global Constraints

- Valores de status: `pending`, `provisioning`, `running`, `error` (lowercase) — para `application_instances`; `jobs` já é `pending`/`running`/`succeeded`/`failed`.
- `port` é nullable → CHECK deve ser `port IS NULL OR (port BETWEEN 1 AND 65535)`.
- Cadeia de migration do alembic: head atual `f6a7b8c9d0e1` (add_application_instances_table). Nova migration com `down_revision = "f6a7b8c9d0e1"`.
- Commits em português, `git add` explícito por arquivo, nunca `git add .`.
- Testes backend: `env -u VIRTUAL_ENV poetry -C <servico> run pytest -q` (ou `-C shared`). Frontend: `npm run test` em `client/frontend/`.

## Review Focus

1. **Dados existentes UPPERCASE migram pra lowercase** — a migration `lower()` é idempotente e não deixa linha UPPERCASE órfã que viole o CHECK novo. Teste na Task 2.
2. **`port` nullable aceita NULL mas rejeita 0 e 65536** — CHECK com `IS NULL` correto. Teste na Task 1.
3. **Endpoint `/status` devolve lowercase** — sem quebrar o contrato do frontend. Teste na Task 4 (backend) + Task 5 (frontend).
4. **`jobs_worker` grava lowercase** — `_mark_instance` não emite mais UPPERCASE (senão o CHECK novo rejeita). Teste na Task 3.
5. **Badge frontend não regride** — `useProvisioningStatus` stop conditions e `STATUS_CONFIG` chaveados em lowercase. Teste na Task 5.

---

### Task 1: Model + schema shared (lowercase + CHECK de porta)

**Files:**
- Modify: `linx_core/shared/src/linx_shared/models/application_instance.py`
- Modify: `linx_core/shared/src/linx_shared/schemas/application.py`
- Modify: `linx_core/shared/tests/test_application_instance_model.py`

**Interfaces:**
- Produces: `APPLICATION_INSTANCE_STATUSES = ("pending", "provisioning", "running", "error")`; `ApplicationStatusValue = Literal["pending","provisioning","running","error"]`; CHECKs `ck_application_instances_status` (lowercase) e `ck_application_instances_port`.

- [ ] **Step 1: Escrever os testes que falham**

Em `test_application_instance_model.py`:
- Atualizar asserts de default: `column.default.arg == "pending"` (linha 89) e `server_default.arg == "pending"` (linha 95).
- Atualizar `instance.status == "pending"` no teste de insert (linha 143).
- Adicionar teste de violação de porta (0 e 65536 → `IntegrityError`, port NULL → aceito):

```python
@pytest.mark.parametrize("bad_port", [0, -1, 65536])
def test_application_instances_rejects_invalid_port(db_session, bad_port):
    application = _application(db_session)
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(ApplicationInstance(app_id=application.id, port=bad_port))
            db_session.flush()

def test_application_instances_allows_null_port(db_session):
    application = _application(db_session)
    db_session.add(ApplicationInstance(app_id=application.id, port=None))
    db_session.flush()
```

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C shared run pytest -q tests/test_application_instance_model.py`
Expected: FAIL — defaults ainda "PENDING"; CHECK de porta inexistente.

- [ ] **Step 3: Implementar**

`application_instance.py`:
- `APPLICATION_INSTANCE_STATUSES` → `("pending", "provisioning", "running", "error")`.
- `status`: `default="pending"`, `server_default="pending"`.
- `CheckConstraint` de status → `status IN ('pending','provisioning','running','error')`.
- Adicionar `CheckConstraint("port IS NULL OR port BETWEEN 1 AND 65535", name="ck_application_instances_port")` em `__table_args__`.
- Nota da política de casing no docstring do módulo.

`schemas/application.py`:
- `ApplicationStatusValue = Literal["pending", "provisioning", "running", "error"]`.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C shared run pytest -q`
Expected: PASS — suíte shared verde.

- [ ] **Step 5: Commit**

```bash
git add linx_core/shared/src/linx_shared/models/application_instance.py linx_core/shared/src/linx_shared/schemas/application.py linx_core/shared/tests/test_application_instance_model.py
git commit -m "chore(shared): status lowercase e CHECK de porta em application_instances (#247)"
```

---

### Task 2: Migration (identity_api)

**Files:**
- Create: `linx_core/services/identity_api/migrations/versions/<novo_id>_lowercase_application_instances_status.py`

**Interfaces:**
- Consumes: CHECK/default lowercase da Task 1.
- Produces: migration com `revision = "<novo_id>"`, `down_revision = "f6a7b8c9d0e1"`.

- [ ] **Step 1: Escrever a migration**

Novo arquivo com upgrade que: (1) `UPDATE application_instances SET status = lower(status)`; (2) drop `ck_application_instances_status`, recria com lowercase; (3) altera `server_default` de `status` para `'pending'`; (4) adiciona `ck_application_instances_port` (`port IS NULL OR port BETWEEN 1 AND 65535`). Downgrade reverte CHECK/default (sem migração reversa de casing — anotar no docstring).

Use `op.execute("UPDATE application_instances SET status = lower(status)")`, `op.drop_constraint("ck_application_instances_status", "application_instances", type_="check")`, `op.create_check_constraint(...)`, `op.alter_column("application_instances", "status", server_default="pending")`.

- [ ] **Step 2: Validar aplicação limpa**

Run: `cd linx_core && env -u VIRTUAL_ENV poetry -C services/identity_api run alembic -c ../../alembic.ini upgrade head`
Expected: aplica sem erro; `alembic check` (ou downgrade/upgrade) sem divergência.

- [ ] **Step 3: Rodar testes de migration existentes**

Run: `env -u VIRTUAL_ENV poetry -C services/identity_api run pytest -q`
Expected: PASS — suíte identity_api verde (as asserções de status serão ajustadas na Task 4; se falharem aqui, sinalizar e seguir, pois Task 4 as corrige).

- [ ] **Step 4: Commit**

```bash
git add linx_core/services/identity_api/migrations/versions/<novo_id>_lowercase_application_instances_status.py
git commit -m "chore(identity_api): migration lowercase status e CHECK de porta (#247)"
```

---

### Task 3: jobs_worker grava lowercase

**Files:**
- Modify: `linx_core/services/jobs_worker/src/jobs_worker/processor.py`
- Modify: `linx_core/services/jobs_worker/tests/test_job_processor.py`

**Interfaces:**
- Consumes: `APPLICATION_INSTANCE_STATUSES` lowercase (Task 1).

- [ ] **Step 1: Escrever os testes que falham**

Em `test_job_processor.py`, trocar os asserts de `instance.status` para lowercase: `"PENDING"` → `"pending"` (linha 98), `"ERROR"` → `"error"` (335, 447, 466), `"RUNNING"` → `"running"` (410, 493, 503), `"PROVISIONING"` → `"provisioning"` (430).

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C services/jobs_worker run pytest -q tests/test_job_processor.py`
Expected: FAIL — processor grava UPPERCASE, teste espera lowercase.

- [ ] **Step 3: Implementar**

`processor.py` `_mark_instance` e chamadas: literais `"PROVISIONING"` (175, 261), `"RUNNING"` (284), `"ERROR"` (357) → lowercase. A condição `instance.status in ("RUNNING", "ERROR")` (177) → `("running", "error")`.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C services/jobs_worker run pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/jobs_worker/src/jobs_worker/processor.py linx_core/services/jobs_worker/tests/test_job_processor.py
git commit -m "chore(jobs_worker): grava status de instância em lowercase (#247)"
```

---

### Task 4: identity_api — testes e endpoint lowercase

**Files:**
- Modify: `linx_core/services/identity_api/tests/test_application_status.py`
- Modify: `linx_core/services/identity_api/tests/test_application_provision.py` (se assertar status)

**Interfaces:**
- Consumes: `ApplicationStatusValue` lowercase (Task 1).

- [ ] **Step 1: Escrever os testes que falham**

`test_application_status.py`: trocar asserts `body["status"]` para lowercase (`"PENDING"`→`"pending"` linha 76, `"PROVISIONING"`→`"provisioning"` 89, `"RUNNING"`→`"running"` 110, `"ERROR"`→`"error"` 124) e os `_set_instance(... status="...")` para lowercase (82, 99, 119, 165).

`test_application_provision.py`: `instance.status == "pending"` (linha 89).

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C services/identity_api run pytest -q tests/test_application_status.py tests/test_application_provision.py`
Expected: FAIL — banco/migration agora grava lowercase, teste espera UPPERCASE (ou vice-versa).

- [ ] **Step 3: Ajustar o que a API devolve (se necessário)**

`routes/application_status.py` não muda (o `cast` segue válido; o Literal já é lowercase). Se o teste falhar por valor, a causa é o dado no `_set_instance` — corrigido no Step 1. Sem código de rota a alterar.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C services/identity_api run pytest -q`
Expected: PASS — suíte identity_api completa verde.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/tests/test_application_status.py linx_core/services/identity_api/tests/test_application_provision.py
git commit -m "test(identity_api): status lowercase no endpoint /status (#247)"
```

---

### Task 5: Frontend lowercase + registro item 3

**Files:**
- Modify: `client/frontend/src/services/app.ts`
- Modify: `client/frontend/src/hooks/useProvisioningStatus.ts`
- Modify: `client/frontend/src/components/ProvisioningStatus.tsx`
- Modify: `client/frontend/src/mocks/handlers.ts`
- Modify: `client/frontend/src/services/app.test.ts`
- Modify: `client/frontend/src/hooks/useProvisioningStatus.test.tsx`
- Modify: `client/frontend/src/components/ProvisioningStatus.test.tsx`

**Interfaces:**
- Consumes: `ApplicationStatusValue` lowercase (Task 1). Valores: `pending`, `provisioning`, `running`, `error`.

- [ ] **Step 1: Escrever os testes que falham**

- `app.test.ts`: `'RUNNING'` → `'running'` (linhas 76, 82).
- `useProvisioningStatus.test.tsx`: todos `'PENDING'/'PROVISIONING'/'RUNNING'/'ERROR'` → lowercase.
- `ProvisioningStatus.test.tsx`: chaves do `it.each` e usos → lowercase (labels ficam).

- [ ] **Step 2: Rodar para ver falhar**

Run: `cd client/frontend && npm run test`
Expected: FAIL — tipo/serviço ainda UPPERCASE.

- [ ] **Step 3: Implementar**

- `services/app.ts:13-18`: `PROVISIONING_STATUS_VALUES = ['pending','provisioning','running','error']`.
- `useProvisioningStatus.ts:84`: `nextStatus === 'running' || nextStatus === 'error'`.
- `ProvisioningStatus.tsx:13-30`: chaves de `STATUS_CONFIG` → lowercase; labels inalterados.
- `mocks/handlers.ts:92-117`: sequência/override → lowercase.

- [ ] **Step 4: Rodar para ver passar**

Run: `cd client/frontend && npm run test`
Expected: PASS.

- [ ] **Step 5: Registrar item 3 e commit**

Registrar o item 3 (relationship/passive_deletes) como restrição em #60 e #106 via `gh issue comment`. Depois:

```bash
git add client/frontend/src/services/app.ts client/frontend/src/hooks/useProvisioningStatus.ts client/frontend/src/components/ProvisioningStatus.tsx client/frontend/src/mocks/handlers.ts client/frontend/src/services/app.test.ts client/frontend/src/hooks/useProvisioningStatus.test.tsx client/frontend/src/components/ProvisioningStatus.test.tsx
git commit -m "chore(frontend): status de provisionamento em lowercase (#247)"
```

---

## Self-Review

- **Spec coverage:** casing (Tasks 1,3,4,5), CHECK de porta (Tasks 1,2), item 3 (Task 5 step 5), política documentada (Task 1 docstring). Coberto.
- **Step scan:** cada step tem comando + resultado; assinaturas fixas; sem corpo transcript.
- **Type consistency:** `pending/provisioning/running/error` único em todo lugar; `APPLICATION_INSTANCE_STATUSES` e `ApplicationStatusValue` sincronizados.
- **Review Focus:** os 5 itens têm teste nas Tasks 1-5.
- **Proportion:** plano mais curto que o design; só assinaturas e asserts, sem corpos.
