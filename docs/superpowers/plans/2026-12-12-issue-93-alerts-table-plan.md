# Plan — issue #93 `feat(backend): alerts table`

**Design aprovado:** `2026-12-12-issue-93-alerts-table-design.md`
**Branch:** `feat/93-alerts-table`
**Worktree:** `/home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table`
**Regra:** nenhum commit/push/PR sem autorização expressa do humano.

## Pré-condições

- [ ] `git fetch origin`
- [ ] `origin/develop` sem commits pendentes relevantes para `control_api`
- [ ] Working tree principal intocado (branch `feat/89-history-screen` e
      untracked de outros agentes)

## Task 0 — Isolar o trabalho

```bash
git fetch origin
git worktree add /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table -b feat/93-alerts-table origin/develop
git -C /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table merge-base --is-ancestor origin/develop HEAD
git -C /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table status --short   # deve estar limpo
```

Critério: worktree limpo em `origin/develop`; nenhuma alteração no working tree
principal. Se `git worktree add` falhar por branch existente, parar e reportar.

## Task 1 — Teste de regressão (falhando primeiro)

Arquivo: `linx_core/services/control_api/tests/test_alert_model.py`

Adicionar após `test_alert_defaults`:

```python
def test_alert_generates_id_when_omitted(db_session):
    rule = _make_rule(db_session)

    alert = Alert(
        rule_id=rule.id,
        dev_eui="AABBCCDDEEFF0011",
        message="temperature > 50.0",
    )
    db_session.add(alert)
    db_session.commit()
    db_session.refresh(alert)

    assert alert.id is not None
```

Rodar (com Postgres de teste da Task 4 já no ar):

```bash
cd /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table/linx_core
poetry -C services/control_api run pytest \
  tests/test_alert_model.py::test_alert_generates_id_when_omitted -q
```

Esperado antes do fix: falha (`IntegrityError`/NOT NULL no `id`).
Registrar a saída real do teste vermelho.

## Task 2 — Implementação mínima

Arquivo: `linx_core/services/control_api/src/control_api/models.py` (classe
`Alert`), alterar apenas:

```python
id: Mapped[uuid.UUID] = mapped_column(
    UUID(as_uuid=True),
    primary_key=True,
    default=uuid.uuid4,
)
```

Não alterar tabela, colunas, FK, índices ou `grpc_server.py`.

## Task 3 — Repetir o teste

```bash
cd /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table/linx_core
poetry -C services/control_api run pytest \
  tests/test_alert_model.py -q
```

Esperado: todos os testes do model verdes, incluindo o novo.

## Task 4 — Validar a migration em Postgres limpo

```bash
docker run --rm -d --name linx-93-pg \
  -e POSTGRES_USER=linx \
  -e POSTGRES_PASSWORD=ci-db-pass \
  -e POSTGRES_DB=linx \
  -p 55432:5432 postgres:15-alpine
```

Aguardar readiness (não usar sleep cego):

```bash
for i in $(seq 1 30); do
  docker exec linx-93-pg pg_isready -U linx -d linx && break
  sleep 1
done
```

Aplicar as duas cadeias (identidade cria `tenant`/`application`; controle cria
`rule`/`alert`):

```bash
cd /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table/linx_core
export DATABASE_URL='postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx'
poetry -C services/identity_api run alembic -c ../../alembic.ini upgrade head
poetry -C services/control_api run alembic -c alembic.ini upgrade head
```

Evidência dos critérios de aceite:

```bash
docker exec linx-93-pg psql -U linx -d linx -c '\d alert'
docker exec linx-93-pg psql -U linx -d linx -c \
  "SELECT column_name, data_type, is_nullable, column_default \
   FROM information_schema.columns WHERE table_name='alert' ORDER BY ordinal_position;"
```

Esperado: 6 colunas (`id`, `rule_id`, `dev_eui`, `triggered_at`, `message`,
`notified`); `notified` com default `false`. Salvar a saída no relatório.

Limpeza ao final da task (somente este container):

```bash
docker rm -f linx-93-pg
```

## Task 5 — Suíte completa e lint

```bash
cd /home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table/linx_core
export DATABASE_URL='postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx'
poetry -C services/control_api run pytest -q
poetry -C services/control_api run task lint-check
poetry -C services/control_api run task mypy
poetry -C services/control_api run task flake8
```

Registrar resultados reais. Qualquer falha fora dos arquivos da task: reportar,
não corrigir.

## Task 6 — Documentos no repo

Copiar o design e este plan para o destino versionado:

- `docs/superpowers/specs/2026-12-12-issue-93-alerts-table-design.md`
- `docs/superpowers/plans/2026-12-12-issue-93-alerts-table-plan.md`

Ajustar os caminhos internos (worktree/branch) se necessário.

## Task 7 — Parada para autorização

Apresentar ao humano:

1. `git status --short` e `git diff --stat` do worktree.
2. Lista de arquivos alterados (somente os desta task).
3. Resultados reais dos testes/migration/lint.
4. Proposta de commit (somente com autorização):
   `fix(control-api): adiciona default de id no model Alert (#93)`
   com `git add` explícito de cada arquivo.

Aguardar "pode commitar" antes de qualquer `git commit`, `git push` ou `gh pr
create`. PR, quando autorizada: base `develop`, head `feat/93-alerts-table`,
corpo referenciando #93 e #336 e comprovando os critérios de aceite.

## Task 8 — Endpoint REST de alertas (issue #395)

Entregue na mesma PR por decisão do humano.

1. `routes/alerts.py`: `GET /api/v1/alerts?skip=&limit=&since=`, ordenado por
   `triggered_at DESC, id DESC`; token de serviço/admin global veem tudo;
   não-admin filtra por `TenantUser` e recebe 403 sem vínculo.
2. `AlertResponse` em `schemas.py`; router registrado em `main.py`.
3. `tests/test_alerts.py`: ordenação, paginação, `since` inclusivo, timezone e
   escopo por tenant.

## Task 9 — Formatação da migration 0002

`black` em `migrations/versions/0002_create_alert_table.py` (arquivo que
`task lint-check` acusava; CI não cobre `migrations/`). Apenas quebra de linha
do `sa.Column("notified", ...)`.


## Critérios de conclusão

- [ ] Teste novo falhou antes e passou depois.
- [ ] Migration `0002` aplicada em Postgres limpo; `\d alert` com 6 colunas e
      `notified` default `false`.
- [ ] Suíte do `control_api` verde (ou falhas fora de escopo documentadas).
- [ ] Lint/mypy/flake8 verdes para os arquivos tocados.
- [ ] Nenhum arquivo de outra issue alterado.
- [ ] PR/commit somente após autorização expressa.
