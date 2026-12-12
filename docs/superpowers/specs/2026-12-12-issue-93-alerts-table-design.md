# Design — issue #93 `feat(backend): alerts table`

**Data:** 2026-12-12
**Issue:** [#93](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/93)
**Branch:** `feat/93-alerts-table` (worktree isolado, a partir de `origin/develop`)
**Destino final deste documento:** `docs/superpowers/specs/2026-12-12-issue-93-alerts-table-design.md`

## Intenção e contexto

A #93 pede o model SQLAlchemy `Alert` e a migration correspondente da tabela de
alertas disparados (base da tela da #87 e do fluxo UC08).

**Fato relevante do reconhecimento:** a #93 já foi implementada pela #336
(commit `a0707d0`, PR #342). O que existe hoje em `develop`:

- `linx_core/services/control_api/src/control_api/models.py` — `Alert` com as 6
  colunas exigidas (`id`, `rule_id`, `dev_eui`, `triggered_at`, `message`,
  `notified`), `notified` com `default=False`/`server_default="false"`,
  `triggered_at` com default UTC, FK `rule.id ON DELETE CASCADE` e índices em
  `rule_id`/`triggered_at`.
- `migrations/versions/0002_create_alert_table.py` — cria a tabela e os índices.
- `tests/test_alert_model.py` — cobre defaults, timezone, NOT NULL, índices e
  cascade.
- `grpc_server.py:ReportViolation` — já insere `Alert` (id = `violation_id`) e
  notifica via #92.

## Objetivos

1. Fechar a única divergência funcional em relação ao spec da issue: `Alert.id`
   sem `default=uuid.uuid4` (no spec o id é gerado pelo model).
2. Provar que a migration `0002` aplica em Postgres limpo e que a tabela tem as
   6 colunas, com `notified` default `false`.
3. Registrar na PR que a #93 foi satisfeita pela #336, com evidências, para
   encerramento da issue.

## Não-objetivos / anti-objetivos

- Renomear `alert` → `alerts`. A convenção do projeto é singular (`rule`,
  `tenant`, `application`) e a migration já está aplicada em ambientes; o texto
  da issue usa `alerts` apenas como nome descritivo. Renomear quebraria o
  contrato existente sem ganho.
- Alterar o fluxo de notificação, idempotência do `ReportViolation` ou o
  contrato gRPC.
- Tocar em arquivos de outras issues presentes no working tree.

## Adendo — endpoint REST de alertas (issue #395)

A tela #87 consome `GET /api/v1/alerts` e o endpoint não existia. Por decisão
do humano, a entrega entra na mesma PR da #93.

- Rota `routes/alerts.py`: `GET /api/v1/alerts?skip=&limit=&since=`, com
  `limit` entre 1 e 200 (default 100), `skip` até 10000, e ordenação
  `triggered_at DESC, id DESC` (desempate estável para paginação). Com `since`
  a ordem é `triggered_at ASC, id ASC`, para o `limit` cortar o lado mais NOVO
  e o cliente alcançar o atraso paginando sem pular itens intermediários.
- Escopo: token de serviço e admin global veem todos; usuário não-admin vê
  apenas alertas de tenants em que possui vínculo (`TenantUser`), com 403
  quando não possui nenhum vínculo. Diferente de `GET /api/v1/tenant`, que
  devolve `200 []` no mesmo caso (aqui o 403 é requisito da #395).
- `since` é inclusivo (`triggered_at >= since`) para o polling não perder
  eventos do mesmo timestamp; `since` sem timezone é rejeitado com 422.
- Resposta: lista de `AlertResponse` (`id`, `rule_id`, `dev_eui`,
  `triggered_at`, `message`), compatível com `alertService` do frontend (aceita
  `id` e o legado `alert_id`).
- Testes: `tests/test_alerts.py` cobre ordenação, paginação, `since` inclusivo,
  timezone obrigatório e escopo por tenant (200/403).


## Abordagens consideradas

1. **Ajuste mínimo + fechar (escolhida).** Adicionar `default=uuid.uuid4` ao
   `Alert.id`, um teste de regressão, rodar migration + suíte. Menor risco,
   zero mudança de schema.
2. **Conformidade literal (`alerts`).** Renomear tabela/índices via nova
   migration e atualizar model/gRPC/testes/docs. Descarte: quebra convenção e
   exige rollout de dados/ambientes para ganho cosmético.
3. **Sem código (só verificar e fechar).** Descarte: deixa a divergência do
   `id` no model, que é justamente o item que o spec define e o código não
   cumpre.
4. **Incluir o endpoint REST.** Descarte: escopo muito maior que "model +
   migration"; deve virar issue própria (ou parte da #87 backend).

## Decisões

- **Id com default:** `mapped_column(UUID(as_uuid=True), primary_key=True,
  default=uuid.uuid4)`. Sem impacto no caminho gRPC, que continua passando
  `violation_id` explícito (idempotência preservada).
- **Migration:** nenhuma nova migration necessária — o default é Python-side,
  não altera DDL. A `0002` permanece como está.
- **Nome da tabela:** `alert` (singular), mantido.
- **Evidência da issue:** relatório final + corpo da PR citam o commit `a0707d0`
  e os testes que cobrem os critérios de aceite.

## Restrições

- Trabalhar em `/home/includeluisferreira/.local/share/opencode/worktree/c74fb5/feat-93-alerts-table` (`git worktree`), nunca na branch
  `feat/89-history-screen` nem no working tree principal.
- Não commitar/pushar/abrir PR sem autorização expressa do humano.
- Testes exigem Postgres em `localhost:55432` (convenção do repo).
- Não remover nem reaproveitar containers/arquivos de outras tasks
  (`linx-test-db-*`, `sga_*`, untracked de outros agentes).

## O que fica para o implementador

- Seguir o plan `2026-12-12-issue-93-alerts-table-plan.md`.
- Se o Postgres de teste não puder subir, registrar o bloqueio em vez de
  declarar "migration aplicada".
