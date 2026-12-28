# Design: Exchange canônica de eventos por tenant (#438)

**Data:** 2026-12-27
**Issue:** #438 (épico #436)
**Escopo:** mover a exchange canônica de eventos de `linx.events` para
`linx.telemetry.{app_id}.events`, preservando fila e routing key atuais, para
que a credencial RabbitMQ derivada do tenant publique e consuma o próprio
namespace.

## Contexto

- A credencial RabbitMQ do tenant (`tenant.{app_id}`) recebe
  `configure`/`write`/`read` com regex
  `^linx\.telemetry\.{app_id}(\.|$)` (`linx_core/shared/src/linx_shared/core/rabbitmq.py`).
- A topologia canônica (#376) publica `CanonicalUplinkEvent` na exchange
  global `linx.events`, com routing key `tenant.{app_id}.canonical` e fila
  `linx.telemetry.{app_id}.canonical`.
- `telemetry_edge` e `telemetry_consumer` declaram e vinculam `linx.events`
  usando a credencial derivada do tenant. O RabbitMQ nega a declaração/binding
  com `ACCESS_REFUSED`, quebrando o consumo do evento canônico.
- O publisher do `control_api` usa credencial administrativa
  (`RABBITMQ_AMQP_URL`), então a ingestão pela API funcionava; o problema está
  nas pontas que usam a credencial do tenant (e no próprio publisher quando
  chamado com essa credencial).
- RabbitMQ valida permissão por **nome de recurso**, não por routing key.
  Conceder ao tenant acesso ao exchange global `linx.events` permitiria
  publicar com routing key de outro tenant. A correção precisa manter a
  fronteira de isolamento no nome dos recursos.

## Objetivos

- Credencial derivada do tenant declara, publica e consome a exchange, fila e
  binding canônicos da própria aplicação.
- Exchange canônica derivada do `app_id`: `linx.telemetry.{app_id}.events`
  (`topic`, durável).
- Fila `linx.telemetry.{app_id}.canonical`, routing key e binding
  `tenant.{app_id}.canonical` permanecem inalterados.
- Publisher compartilhado, `telemetry_consumer`, `telemetry_edge` e testes
  passam a usar a exchange derivada; nenhum código de runtime referencia
  `linx.events`.
- Tenant A não declara, publica, consome nem lê recursos canônicos do tenant B.

## Não-objetivos

- Mudar a receita de credenciais, a regex de permissão ou o provisionamento
  do RabbitMQ.
- Migrar mensagens existentes, renomear a fila canônica ou alterar a routing
  key canônica; a fila do edge precisa migrar para o namespace do tenant
  (decisão abaixo).
- Criar exchange global com autorização por routing key ou plugin de
  autorização customizado.
- Alterar o exchange de telemetria bruta `linx.telemetry.{app_id}`, a fila de
  auditoria ou o fluxo MQTT → `routing`.
- Remover automaticamente a exchange legada `linx.events` de ambientes já
  provisionados; limpeza operacional fica documentada em runbook.

## Restrições

- Regex de permissão do tenant inalterada:
  `^linx\.telemetry\.{app_id}(\.|$)`.
- Exchange canônica: `linx.telemetry.{app_id}.events`, tipo `topic`, durável.
- Fila canônica: `linx.telemetry.{app_id}.canonical`, durável.
- Routing key e binding key: `tenant.{app_id}.canonical`.
- Formato do `CanonicalUplinkEvent` inalterado.
- `app_id` vazio ou composto apenas por espaços na derivação da exchange
  levanta `ValueError`.
- Testes de integração com broker real devem usar credenciais derivadas reais
  do tenant, não o usuário administrativo, para `telemetry_consumer` e
  `telemetry_edge`.
- Seguir `black`/`isort` com linha de 79 caracteres, `flake8` e `mypy`.

## Abordagens consideradas

1. **Exchange canônica por tenant, dentro do namespace (escolhida).**
   Trocar a exchange global por `linx.telemetry.{app_id}.events`. A regex de
   permissão atual já cobre o novo nome; fila e routing key não mudam.
2. **Reutilizar `linx.telemetry.{app_id}` como exchange canônica.**
   Dispensa recurso novo, mas mistura telemetria bruta e eventos canônicos no
   mesmo exchange e faz a fila de auditoria (`#`) receber também os canônicos.
   Aumenta o acoplamento e altera semântica já testada.
3. **Manter `linx.events` e ampliar a permissão do tenant.**
   RabbitMQ não restringe publicação por routing key; o tenant conseguiria
   publicar em `tenant.{outro_app}.canonical`. Rejeitada por violar o critério
   negativo de isolamento.

## Decisões

- `linx_shared.messaging.events.canonical_exchange(app_id: str) -> str`
  deriva `linx.telemetry.{app_id}.events` com a mesma limpeza/validação usada
  por `canonical_routing_key` e `canonical_queue`.
- A constante `CANONICAL_EXCHANGE` é removida; `CANONICAL_EXCHANGE_TYPE`
  permanece `topic`.
- `CanonicalTopology.exchange` e `CanonicalEventPublisher.publish` usam
  `canonical_exchange(app_id)`.
- `ConsumerSettings.canonical_exchange_name` do `telemetry_consumer` e
  `ConsumerSettings.canonical_exchange` do `telemetry_edge` derivam a exchange
  pelo helper compartilhado.
- `telemetry_edge.consumer.declare_topology` exige
  `canonical_exchange_name` explícito, sem fallback para `linx.events`.
- O `control_api` continua publicando com a conexão administrativa
  configurada, agora na exchange por tenant; o `telemetry_consumer` e o
  `telemetry_edge` usam a credencial derivada do tenant.
- A fila `linx.telemetry.{app_id}.canonical` não é renomeada, preservando
  mensagens já enfileiradas e o contrato de consumo.
- A fila do edge passa de `linx.telemetry.edge.{app_id}` (fora do namespace)
  para `linx.telemetry.{app_id}.edge`, coberta pela mesma regex de permissão.
- Ambiente de integração `tests/integration/telemetry` passa a provisionar o
  usuário `tenant.{APP_ID}` via management API antes de subir
  `telemetry_consumer` e `telemetry_edge`, e injeta a URL AMQP derivada nos
  dois serviços. O `routing` permanece administrativo.
- Runbook documenta a exchange legada `linx.events` e a possibilidade de
  remover bindings/exchange órfãos após a migração.

## Implantação

- Não há migration de banco; a fila canônica permanece, mas a fila do edge é
  renomeada para `linx.telemetry.{app_id}.edge` e a antiga fica para limpeza
  operacional.
- No deploy, `telemetry_consumer`/`telemetry_edge` passam a declarar o novo
  exchange e binding no startup; a fila existente continua a mesma.
- Bindings antigos em `linx.events` deixam de ser usados pelo código novo e
  podem ser removidos operacionalmente conforme runbook.
- Rollback de código volta a usar `linx.events`; a fila canônica permanece
  compatível.

## Testes e verificação

- Unitários compartilhados: derivação da exchange por `app_id`, rejeição de
  `app_id` vazio, match da regex do namespace apenas para o próprio tenant,
  publisher/topologia declarando exchange derivada.
- Unitários `telemetry_consumer` e `telemetry_edge`: settings e topologia
  esperam `linx.telemetry.{app_id}.events`.
- Integração com RabbitMQ real (`test_isolation_integration.py`): credencial
  derivada declara, publica e consome a exchange/fila canônica do próprio
  tenant; tenant A recebe negação ao tentar declarar, consumir ou publicar em
  recursos canônicos do tenant B.
- Integração ponta a ponta (`tests/integration/telemetry`): `telemetry_consumer`
  e `telemetry_edge` sobem com credencial derivada; evento canônico publicado
  pelo publisher com a credencial do tenant chega ao store, é declarado e
  consumido pela fila do edge (consumers ≥ 1 e ack da fila) e ao endpoint do
  edge.
- Verificação final: `black`/`isort`/`flake8`/`mypy` e `pytest` nos pacotes
  alterados, além da suíte de integração de telemetria.
