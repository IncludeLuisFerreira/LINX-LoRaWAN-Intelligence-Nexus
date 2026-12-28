# ADR 0002 — Fronteira `identity_api` (Identity & Access) × `control_api` (Control Plane)

- **Status:** Aceito
- **Data:** 2026-12-11
- **Contexto da issue:** #335 (implementação rastreada em #334 e #90)
- **Decisores:** equipe LINX

## Contexto

O `identity_api` nasceu como serviço de identidade, mas passou a acumular o
CRUD de domínio do plano de controle — tenants, applications, devices, device
profiles e jobs — além de autenticação, RBAC, usuários e convites. São dois
bounded contexts no mesmo processo: qualquer mudança de domínio redeploya o
serviço de autenticação, o nome deixa de descrever o conteúdo e o raio de
impacto de uma falha cresce. É um god service em formação.

A fronteira é confirmada pela exclusividade de dados: usuários, convites e
credenciais têm tabelas próprias; tenants, applications, devices, device
profiles e jobs formam o domínio de orquestração. Nenhum dos dois contextos
precisa ler as tabelas do outro se a autenticação for stateless.

Trabalhos anteriores: a #90 inaugurou o `control_api` (nome de trabalho nas
issues: `saas_api`) com `POST /api/v1/rules` e `SyncRule`; a #334 executa a
extração dos routers restantes.

## Opções consideradas

1. **Continuar no `identity_api` (não fazer nada).**
   - Menor esforço imediato, sem custo de migração.
   - Rejeitada: acopla a cadência de deploy de auth e de domínio; qualquer
     incidente de domínio derruba login; a dívida cresce a cada domínio novo.
     A cura do god service é a definição explícita do que o serviço faz e não
     faz, revisitada deliberadamente.

2. **Big-bang rewrite (novo serviço reimplementa tudo e corta de uma vez).**
   - Estado final limpo, sem coexistência.
   - Rejeitada: exige equivalência completa antes de qualquer entrega, não tem
     rollback por fase e concentra o risco em uma única janela. O Strangler Fig
     permite cortes pequenos, cada um reversível na borda.

3. **Strangler Fig incremental (escolhida).**
   - Migrar router por router, provando equivalência antes de cada cutover e
     mantendo a URL externa `/api/v1/...` inalterada.
   - Custo: coexistência temporária, roteamento na borda e testes de integração
     por fase.

Um microsserviço por domínio também foi descartado por enquanto: fragmenta a
operação antes de existir necessidade comprovada. A separação pode acontecer
depois, dentro do `control_api`.

## Decisão

- **`identity_api` = Identity & Access apenas:** autenticação (JWT/OAuth2/
  Cognito), RBAC, gestão de usuários, convites e criptografia de credenciais.
  Nenhum CRUD de domínio de orquestração nasce aqui.
- **`control_api` = Control Plane / Provisionamento:** tenants, applications,
  devices, device profiles, jobs, rules, alerts, downlinks e o RPC gRPC
  `ReportViolation`. **Novos domínios nascem aqui por padrão.**
- **Migração:** Strangler Fig incremental (#334), router por router, com
  roteamento na borda. A URL externa `/api/v1/...` permanece inalterada para o
  frontend e clientes externos; só o destino interno muda.
- **Anti-corruption layer:** o `control_api` valida o access JWT pela chave
  pública compartilhada (`linx_shared.auth`) e aplica RBAC pelas claims
  (`is_admin`, `permissions`). Ele nunca abre sessão no banco do `identity_api`;
  quem precisar de dados de identidade consulta a API, não a tabela.
- **Revogação (emendado pela #446 / ADR 0004):** o `control_api` continua sem
  ler tabelas do `identity_api`, mas consulta no Redis compartilhado a
  denylist de `sid` e as versões `auth:ver:{sub}` / `auth:tenant_ver:{sub}:{tenant_id}`.
  Access token carrega `ver` (legado=0), `tenant_ver` e `sid`; remoção/
  rebaixamento de membership faz bump tenant, desativação/remoção de usuário
  faz bump global, e logout revoga `jti`+`sid` da sessão corrente. Chave
  ausente=0 só é segura com Redis `maxmemory-policy noeviction` e TTL de
  versão (8 dias) maior que access+refresh. Redis indisponível é fail-closed
  (503); flags fail-open explícitas são auditadas.
- A fronteira é deliberada e revisável: mudá-la exige um novo ADR.

## Consequências

- O `identity_api` encolhe para as rotas `auth`, `cognito_auth`, `user` e
  `invite` mais `security.py`/`authorization.py`; a criptografia de credenciais
  fica na biblioteca comum (`linx_shared.crypto`). Coesão real com o nome.
- Mudanças de domínio deixam de exigir redeploy do serviço de autenticação;
  cadência de deploy e blast radius ficam separados.
- A borda (gateway/ingress) vira ponto crítico de roteamento: `/api/v1/auth` →
  `identity_api`; demais `/api/v1/...` → `control_api`. Precisa de teste de
  contrato e de rollback por rota.
- Durante as fases, rotas migradas e não migradas coexistem; reverter uma fase
  significa reverter a rota na borda ao serviço anterior.
- Chamadas internas ganham custo de rede e contrato; a validação stateless do
  JWT mantém o caminho quente sem consulta ao banco de identidade.
- Nova dependência operacional: o `control_api` precisa da chave pública de
  validação do JWT no startup; ausência deve falhar de forma explícita.
- Regra permanente: nenhum domínio novo entra no `identity_api`.

## Implementação

- **#90** — criação do `control_api` e `POST /api/v1/rules` com `SyncRule`
  (registro histórico ainda com o nome `saas_api`).
- **#334** — extração Strangler Fig dos routers de domínio: device profile,
  devices, applications, jobs e tenant (uma PR por fase, com rollback na borda).
- **PRD §7** (Arquitetura de Alto Nível, ~linha 183) — composição do plano de
  controle em `identity_api` + `control_api`.
- **`SPRINTS_BACKLOG.md`** — Sprint 6 (motor de regras, downlink e alertas).
