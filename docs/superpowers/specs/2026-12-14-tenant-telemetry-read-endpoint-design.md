# Endpoint de leitura de telemetria por tenant e substituição da integração ThingsBoard outbound

## Intenção

Permitir que um serviço externo, como o ThingsBoard, consulte a telemetria de
uma aplicação do LINX por um endpoint gerado pelo próprio LINX, autenticado por
uma credencial dedicada. A telemetria deve viver apenas no banco do tenant, não
num banco central compartilhado por todos os clientes.

A integração ThingsBoard deixa de ser um push do LINX para uma URL informada
(`POST` na Device HTTP API) e passa a ser um `GET` que o ThingsBoard faz no
endpoint do tenant. O fluxo outbound antigo — adapters, worker, entregas,
`device_tokens` do ThingsBoard e configuração de URL/tokens no card — é
substituído, não mantido em paralelo.

## Objetivos

- Expor, por aplicação, um endpoint `GET` de leitura de telemetria com filtro
  opcional por `dev_eui`, período e paginação.
- Gerar e gerenciar no LINX a credencial de leitura desse endpoint, exibindo-a
  uma única vez e permitindo rotação/revogação.
- Isolar a execução por tenant: cada tenant tem seu próprio banco TimescaleDB e
  seu próprio serviço de borda de telemetria.
- Eliminar o uso do `TimescaleDB` central e do `telemetry_edge` central:
  telemetria, webhooks e o endpoint externo rodam por tenant.
- Remover o pipeline outbound de boards (ThingsBoard) antes de introduzir o
  novo fluxo.

## Não-objetivos

- `POST`/`PUT`/`PATCH`/`DELETE` no endpoint externo; o MVP é somente leitura.
- Gestão de sensores/dispositivos ou comandos a partir do ThingsBoard.
- Suporte a boards além do ThingsBoard.
- Alterar o formato dos dados armazenados na hypertable `telemetry` do tenant.
- Migrar dados históricos de webhooks já existentes no Postgres central; a
  entrega cria o armazenamento no banco do tenant e o central sai do caminho
  ativo.

## Abordagens consideradas

1. **Rota única central no gateway/`telemetry_edge` central**, que identifica o
   tenant pela credencial e consulta o banco dele. Descartada: exige que o
   plano de controle tenha acesso e credenciais de todos os bancos dos tenants,
   concentrando o isolamento num único serviço.
2. **Um único serviço de telemetria por tenant**, evoluindo o
   `telemetry_consumer` para absorver também histórico/SSE/externo. Descartada
   pelo usuário: mistura ingestão/persistência com borda de leitura.
3. **Dois serviços por tenant (escolhida)**:
   - `telemetry_consumer`: ingestão AMQP, persistência no TimescaleDB local,
     REST/WS do dashboard e motor de regras.
   - `telemetry_edge` no `client/`: serviço de borda de leitura do tenant,
     lendo o mesmo TimescaleDB local, servindo histórico/SSE, o novo endpoint
     externo de telemetria e o fan-out/entrega de webhooks.

## Desenho escolhido

### Topologia por tenant

```text
thingsboard ──GET /api/v1/ext/v1/telemetry──► nginx/TLS do tenant
                                                      │
                                                      ▼
                                          telemetry_edge (tenant)
                                          ├─ autentica token localmente
                                          ├─ valida cache da integração
                                          └─ lê TimescaleDB do tenant ◄── telemetry_consumer
                                                                              ▲
                                                            fila RabbitMQ do tenant
```

- Cada stack do `client/` representa um ambiente por **aplicação** (`APP_ID`
  próprio, um banco `tenantdb` e um `telemetry_edge`); múltiplas aplicações no
  mesmo stack ficam fora do MVP.
- `client/docker-compose.yml` ganha o serviço `telemetry_edge` ao lado de
  `timescaledb` e `telemetry_consumer`.
- `telemetry_consumer` continua sendo o único responsável por gravar na tabela
  `telemetry`.
- O `telemetry_edge` do tenant não grava na tabela `telemetry`; ele lê o banco
  local para histórico/GET externo e consome uma fila própria do tenant (cópia
  do exchange `linx.telemetry.{app_id}`) apenas para fan-out ao vivo
  (SSE/webhooks). A fila dedicada evita competir com a fila de ingestão do
  `telemetry_consumer`.
- O `telemetry_edge` central e o `timescaledb-central` saem do caminho e da
  implantação: nenhum dado de telemetria ou de webhooks fica no banco central.
- Webhooks no tenant: endpoints/entregas são persistidos no schema do
  TimescaleDB local (`client/db/schema.sql`), e os workers de dispatch/retry
  rodam no `telemetry_edge` do tenant. Os contratos JWT do `control_api` são
  mantidos, mas o `control_api` encaminha o CRUD ao `telemetry_edge` do tenant
  (serviço autenticado por token de serviço), sem gravar essa configuração no
  Postgres central.

### Endpoint externo

- Rota interna no `telemetry_edge` do tenant:
  `GET /api/v1/ext/v1/telemetry`.
- Exposição externa pelo nginx/TLS do tenant (`FRONTEND_DOMAIN`): location
  dedicado `/ext/` com `proxy_pass` somente para o `telemetry_edge`, de modo
  que a URL pública fica
  `https://<FRONTEND_DOMAIN>/ext/telemetry` (sem conflitar com `/api/`, que
  aponta para o backend central).
- A UI monta a URL pública com `window.location.origin` + `/ext/telemetry`; o
  backend devolve apenas o path/contrato, sem precisar conhecer o domínio de
  cada tenant. A URL é por aplicação (o ambiente já é escopado por `APP_ID`).
- Query params:
  - `dev_eui` (opcional): filtra um sensor; ausente retorna todos os devices da
    aplicação.
  - `from`, `to` (opcionais): intervalo ISO-8601.
  - `limit`: `1..1000`, default `100`.
  - `before`: cursor opaco `time|dev_eui|event_type`.
- Resposta no mesmo contrato de leitura já usado pelo tenant:
  `{ "items": [...], "next_cursor": "..." }`, ordenado do mais recente para o
  mais antigo.
- `401` para credencial ausente/inválida/revogada; `403` para integração
  desabilitada; `422` para cursor/parâmetros inválidos; `503` se o banco local
  estiver indisponível.

### Credencial de leitura

- Credencial opaca de alta entropia, exibida em texto claro **uma única vez**
  na criação ou rotação; armazenada apenas como hash (SHA-256) e prefixo de
  identificação.
- Formato de header: `Authorization: Bearer <token>`.
- O `control_api` é dono do ciclo de vida: gerar, rotacionar (revoga a anterior
  imediatamente), desabilitar e excluir a integração.
- O `telemetry_edge` do tenant puxa periodicamente o hash/estado habilitado do
  `control_api` por endpoint interno autenticado por token de serviço e mantém
  cache local com TTL curto (30s, mesmo padrão do cache de integrações
  existente). A validação por requisição é local, sem chamada ao `control_api`.
  Se a sincronização falhar, mantém o último estado conhecido e tenta de novo
  com backoff; falha fechado (`401`/`403`) quando nunca houve credencial ativa
  em cache ou quando o último estado conhecido está revogado/desabilitado.
- A integração continua uma por aplicação/kind (`thingsboard`), reutilizando a
  tabela `board_integrations` como registro da integração de leitura; os campos
  antigos de outbound (`base_url`, `mode`, `device_map`, `send_radio`,
  `device_tokens`, `remove_device_euis`) saem do contrato e das respostas.
- A UI da aplicação gera o endpoint/credencial, mostra a URL e o token uma vez,
  permite rotacionar/revogar, desabilitar e excluir; a tela de “Entregas” do
  fluxo outbound sai.

### Limpeza inicial (primeiro commit da implementação)

O primeiro commit da implementação será dedicado apenas a remover o que o fluxo
outbound antigo usa e que não será reaproveitado:

- Remover o worker/adapters de boards do `telemetry_edge`:
  `boards/` (inclusive `thingsboard.py`), `board_dispatch.py`,
  `board_retry.py`, `board_delivery.py`, `board_repository.py` e seus testes.
- Remover a criação/agendamento desses workers no `main.py` e as variáveis de
  configuração exclusivas de boards/`LINX_ENCRYPTION_KEY` se ficarem sem uso
  nesse serviço.
- Remover `board_deliveries` (modelo, migration de remoção e referências) e os
  endpoints `/deliveries`.
- Retirar do contrato de `board_integrations` os campos de outbound e tokens de
  device; manter o esqueleto da integração que será reutilizado pelo endpoint.
- Na migration de limpeza, preservar as linhas existentes de
  `board_integrations` como shell desabilitado (`enabled=false`), limpar
  `config`/`credentials_encrypted` antigos e não expor endpoint até o usuário
  gerar nova credencial; não apagar as linhas.
- Atualizar testes de `telemetry_edge`, `control_api` e UI que dependiam do
  outbound, sem tocar em arquivos fora do escopo da issue.
- Atualizar documentação/runbook da integração ThingsBoard para refletir a
  remoção do outbound antes do novo fluxo entrar.

A nova credencial/hash e o endpoint serão introduzidos nos commits seguintes,
não misturados à limpeza.

## Restrições e decisões de implementação

- Nenhum segredo em logs, responses de listagem ou estado global; token só
  aparece na resposta de criação/rotação.
- O endpoint externo não recebe `app_id` na rota: o isolamento é pelo processo
  do tenant (`APP_ID`) e pelo hash/estado da integração sincronizado.
- A tabela `telemetry` e seus índices permanecem iguais; a consulta reutiliza a
  camada `TelemetryStore`/`db.fetch_telemetry` já existente no tenant, apenas
  exposta com autenticação externa própria.
- Nada de banco central de telemetria ou de `telemetry_edge` central no caminho
  de leitura/gravação/fan-out; telemetria, SSE, webhooks e boards/endpoint são
  responsabilidade do `telemetry_edge` de cada tenant.
- O `telemetry_edge` do tenant usa o TimescaleDB local também para a
  configuração/estado de webhooks; `WEBHOOK_DB_URL` deixa de apontar para o
  Postgres central.
- Remove-se da implantação o serviço `telemetry_edge` central e o
  `timescaledb-central` depois que o `telemetry_edge` do tenant entra em vigor;
  os documentos/Compose/Secrets devem ser limpos para não deixar dependência
  morta.

## Critérios de aceite

1. A limpeza inicial remove o fluxo outbound e não deixa testes/imports
   quebrados do pipeline de boards.
2. Cada tenant sobe `timescaledb`, `telemetry_consumer` e `telemetry_edge`, e a
   telemetria continua sendo persistida pelo `telemetry_consumer` no banco
   local.
3. A UI gera endpoint + token uma vez, e o `GET /api/v1/ext/v1/telemetry` do
   tenant retorna a telemetria do `dev_eui` filtrado (ou de todos os devices
   quando ausente), paginada.
4. Token inválido/revogado retorna `401`; integração desabilitada retorna `403`;
   outro tenant/ambiente não acessa telemetria alheia.
5. Rotacionar a credencial invalida a anterior em, no máximo, o TTL do cache
   local do `telemetry_edge`.
6. O banco central de telemetria não é usado para gravar/ler esses dados.
7. Webhooks são configurados e entregues pelo `telemetry_edge` do tenant, com
   estado no banco local; o `telemetry_edge` central e o `timescaledb-central`
   não fazem parte mais da implantação ativa.

## Status de implementação

Decisões implementadas na branch `feat/tenant-telemetry-read-endpoint`:

- [x] Fluxo outbound de boards (adapters, worker, entregas, `device_tokens`)
  removido e migration preserva `board_integrations` desabilitadas.
- [x] `telemetry_edge` por tenant com histórico/SSE, webhooks no TimescaleDB
  local, endpoint externo `GET /api/v1/ext/v1/telemetry` e proxy nginx
  dedicado `/ext/` preservando `Authorization`.
- [x] Credencial de leitura gerada/rotacionada/revogada pelo `control_api`,
  exibida uma única vez e sincronizada pelo cache local do edge (TTL 30s).
- [x] `telemetry_edge` central e `timescaledb-central` removidos da
  implantação e do caminho ativo; `integration_edge` resolve o edge por app.
- [x] UI do card ThingsBoard gera endpoint/token e gerencia rotação, estado e
  exclusão; tela de entregas removida.

Cobertura ponta-a-ponta: contrato HTTP em
`client/services/telemetry_edge/tests/test_e2e_contract.py` (forma
`{items, next_cursor}`, filtro `dev_eui`, paginação keyset, isolamento de app,
erros `401/403/422/503` e roteamento nginx/compose) e fluxo real com
consumer/TimescaleDB/edge em
`tests/integration/telemetry/test_tenant_endpoint_contract.py`.
