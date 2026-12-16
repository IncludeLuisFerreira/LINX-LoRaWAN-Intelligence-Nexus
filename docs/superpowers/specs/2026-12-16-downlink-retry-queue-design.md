# Design: Downlink resiliente do frontend ao ChirpStack (#108)

**Data:** 2026-12-16
**Issues absorvidas:** #108, #96, #97
**Escopo:** publicar downlinks do frontend até o `control_api` e enfileiramento
confiável no ChirpStack por gRPC, com retry/backoff e fila persistente quando o
provedor falha.

## Contexto

O caminho atual já existe: o `DownlinkModal` do frontend envia
`POST /api/v1/downlinks`; o gateway encaminha ao `control_api`; `DownlinkService`
resolve o adapter do provedor e chama `ChirpStackClient.enqueue()` por gRPC. Se o
ChirpStack falhar, a API responde `502` e o comando é perdido. As issues #96
(`downlink_queue`) e #97 (worker) não foram implementadas. A #108 nasceu falando
em retry de `publish()` MQTT e fallback para `downlink_queue`, mas o caminho real
atual é gRPC e o ChirpStack não tem tópico MQTT de downlink configurado.

## Objetivo

- Manter o contrato do frontend e responder `202 {"status": "queued"}` quando o
  downlink for aceito para entrega (imediata ou enfileirada).
- Tentar o envio imediato ao provedor; em falha transitória, persistir o
  downlink original em `downlink_queue` sem perder bytes, `f_port` ou
  `confirmed`.
- Reprocessar itens `pending` com backoff exponencial até `max_attempts`,
  marcando `sent` + `sent_at` no sucesso e `failed` no esgotamento.
- Aplicar o mesmo comportamento às rotas JWT, externa e interna.

## Não-objetivos

- Alterar o modal/contrato do frontend.
- Criar um dispatcher MQTT separado ou mudar o protocolo de saída do
  ChirpStack.
- Idempotência forte além da reserva atômica do worker (o envio gRPC pode
  duplicar em caso de timeout após aceite remoto).

## Abordagens consideradas

1. **Retry + `downlink_queue` + worker no `control_api` via gRPC (escolhida).**
   Aproveita `DownlinkService`, os adapters #376 e o banco/migrations do
   `control_api`; mantém o fluxo frontend → control_api → ChirpStack.
2. **Dispatcher MQTT no `routing`.** Atende a letra da #108, mas o ChirpStack
   atual só está configurado para eventos MQTT; não há command topic de
   aplicação e isso duplicaria a fronteira de adapters do `control_api`.
3. **Helper isolado em `routing/backoff.py`.** Não fecha o fluxo real e não
   persiste o downlink; rejeitado.

## Decisões

- Tabela `downlink_queue` no Postgres do `control_api`:
  `id UUID`, `tenant_id`, `application_id`, `network_connection_id` (nullable,
  `ON DELETE SET NULL`), `dev_eui`, `payload` (`LargeBinary`, bytes originais),
  `f_port`, `confirmed`, `status` (`pending|sent|failed` via check constraint),
  `attempts`, `last_error`, `scheduled_at`, `sent_at`, `created_at`.
- `scheduled_at` é a próxima tentativa devida. No claim do worker vira um lease
  (`now + claim_ttl`) para retomar após crash.
- `DownlinkService.enqueue`: tenta imediatamente uma vez. Sucesso retorna
  `202 queued` sem criar linha. Falha `ProviderUnsupportedOperation` continua
  `400`. Falha transitória (`ExternalServiceError`/`ProviderError`) cria linha
  `pending` com `attempts=1`, `last_error` e `scheduled_at=now+backoff(1)` e
  retorna `202 queued`.
- Worker `DownlinkRetryWorker`: seleciona `pending` devidos, reivindica de forma
  atômica, reenvia pelo adapter e atualiza o status. `ProviderUnsupportedOperation`
  falha imediatamente; outras falhas agendam retry ou marcam `failed` ao atingir
  `max_attempts`.
- Config padrão: `DOWNLINK_WORKER_ENABLED=true`, intervalo `30s`, `max_attempts=3`,
  backoff base `2s`, teto `30s`, claim TTL `30s`.
- As rotas `POST /api/v1/downlinks`, externa e `/internal/v1/.../downlinks`
  passam todas por `DownlinkService`.
- O frontend não muda: o modal já envia o payload base64 e mostra sucesso ao
  receber `202`.

## Testes e verificação

- Model/migration: payload binário preservado, defaults (`pending`, `attempts=0`,
  `sent_at=None`).
- Serviço: falha do ChirpStack enfileira linha `pending` com payload original,
  `f_port`, `confirmed`, backoff e retorna `202`; esgotamento imediato marca
  `failed`.
- Worker: sucesso marca `sent`+`sent_at`; falha mantém `pending` com backoff;
  esgotamento marca `failed`; provider não suportado falha sem retry; itens
  futuros são ignorados; claim é atômico.
- Rotas JWT/externa/interna: sucesso continua `202`; falha do provedor retorna
  `202` e cria item na fila.
- Verificação manual ponta a ponta: com o stack local, enviar comando pelo
  frontend e confirmar no ChirpStack; derrubar o ChirpStack, enviar novamente,
  ver o item em `downlink_queue`, subir o ChirpStack e verificar `sent`.
