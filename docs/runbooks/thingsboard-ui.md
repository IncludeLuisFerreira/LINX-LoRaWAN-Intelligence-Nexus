# Runbook — Integração ThingsBoard pela UI do LINX

O fluxo outbound anterior foi removido. A integração agora provisiona um
endpoint de **leitura** por tenant (`GET /ext/telemetry`) e uma credencial
dedicada (`linx_brd_...`). Não há configuração de URL de destino do board,
`device_tokens` nem tela de entregas.

## Gerar endpoint e credencial

1. Abra a aplicação → aba **Integrações**.
2. No card **Integração ThingsBoard**, clique em **Gerar endpoint**.
3. Copie a URL pública exibida (`https://<FRONTEND_DOMAIN>/ext/telemetry`) e o
   token mostrado no diálogo. O token é exibido **uma única vez**; guarde-o no
   ThingsBoard antes de fechar.
4. Configure o ThingsBoard para fazer `GET` na URL com o header
   `Authorization: Bearer <token>` (consulte `docs/integracoes/thingsboard.md`
   para parâmetros e paginação).

## Ciclo de vida

- **Rotacionar**: confirmação → revoga a credencial anterior e exibe uma nova
  uma única vez. O `telemetry_edge` do tenant sincroniza o novo hash no
  máximo em ~30 s (TTL do cache local); após isso a anterior retorna `401`.
- **Desabilitar**: com confirmação → leituras passam a retornar `403`; a
  credencial é preservada.
- **Habilitar**: reativa a integração desabilitada.
- **Excluir**: com confirmação → remove a integração e invalida a credencial.

Há uma integração por aplicação/`kind = thingsboard`; o isolamento é sempre
por tenant (`APP_ID` do `telemetry_edge` local) e pela credencial da aplicação.

## Diagnóstico

| Sintoma | Verificação |
| ------- | ----------- |
| `401` no `GET /ext/telemetry` | Token copiado corretamente? Foi rotacionado, revogado ou excluído? O edge do tenant já sincronizou (aguarde até 30 s)? |
| `403` | Integração desabilitada na UI; clique em **Habilitar**. |
| `422` | Revise `from`/`to`, `limit` (`1..1000`) e `before` (cursor retornado em `next_cursor`). |
| `503` | Banco local do tenant indisponível ou credencial ainda não sincronizada no edge do tenant. Verifique `telemetry_edge`/`timescaledb` do tenant. |
| `404` na URL pública | Confirme o path exato `/ext/telemetry` (**não** `/api/v1/ext/v1/...`, que é a API externa do plano de controle) e o domínio TLS do tenant. |

- Integrações criadas antes da limpeza aparecem desabilitadas e sem
  configuração; gere uma nova credencial para usá-las.
- O `telemetry_edge` lê o TimescaleDB local do tenant; não consulte o antigo
  `timescaledb-central` (fora da implantação).
- O token nunca aparece em listagens, logs ou respostas de atualização; apenas
  criação/rotação o devolvem uma vez.

## Limpeza de brokers já atualizados

O `routing` deixou de declarar a fila durável central
`linx.telemetry.central` e os bindings antigos, mas o RabbitMQ não remove
filas/bindings pré-existentes durante um upgrade. Execute uma vez após
atualizar (idempotente; pode repetir com segurança):

```bash
# Via CLI do broker (container do RabbitMQ):
rabbitmqctl delete_queue linx.telemetry.central

# Ou pela API de gestão (vhost / codificado como %2F):
curl -fsS -u "$RABBITMQ_ADMIN_USER:$RABBITMQ_ADMIN_PASSWORD" \
  -X DELETE \
  "$RABBITMQ_MANAGEMENT_URL/api/queues/%2F/linx.telemetry.central"
```

A exclusão da fila remove os bindings de entrada (exchanges
`linx.telemetry.<app_id>` com `application.<app_id>.#` e
`linx.telemetry.<app_id>.events` com `tenant.<app_id>.canonical`). Se houver
bindings órfãos apontando para uma fila já removida, remova-os pelo
`rabbitmqadmin`/API de gestão após conferir:

```bash
rabbitmqctl list_queues name | grep '^linx.telemetry.central$' || true
rabbitmqctl list_bindings | grep 'linx.telemetry.central' || true
```

Confirme que ambos os comandos não retornam mais entradas. O tráfego ativo do
tenant usa apenas `linx.telemetry.<app_id>`, `linx.telemetry.<app_id>.events`,
`linx.telemetry.{app_id}.canonical` (ingestão canônica) e
`linx.telemetry.<app_id>.edge`; não há mais consumidor central.

A exchange global `linx.events` e bindings `tenant.*.canonical` são legado
anterior a #438: o código novo não os declara nem os consome. Bindings/exchange
órfãos podem ser removidos pelo `rabbitmqctl`/API de gestão após conferir
`rabbitmqctl list_bindings | grep 'linx.events'`. A fila antiga do edge
`linx.telemetry.edge.<app_id>` também pode ser removida após a migração para
`linx.telemetry.<app_id>.edge`.
