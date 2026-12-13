# Bridge de eventos canônicos para o telemetry-edge (#401)

## Problema

A ingestão canônica (#376) publica `CanonicalUplinkEvent` em `linx.events`
com routing key `tenant.{app_id}.canonical`. O `telemetry_edge` assina apenas
exchanges `linx.telemetry.{app_id}` no contrato legado:

- routing key `application.{app_id}.device.{dev_eui}.{event_type}` (5 partes);
- corpo com `payload` como objeto.

Sem binding no exchange canônico, uplinks de TTN/Everynet/generic aceitos pela
API externa não alcançam store central, SSE nem webhooks. O caminho
ChirpStack → middleware → `linx.telemetry.{app}` continua funcionando.

## Decisão

Estender o `telemetry_edge` para consumir os dois contratos, sem tocar no
publisher canônico nem no fluxo legado:

1. `declare_topology` sempre declara e liga o exchange `linx.events` à fila
   central `linx.telemetry.central` com binding key `tenant.*.canonical`.
   O binding é idempotente e restrito ao formato canônico: outros eventos
   futuros no mesmo exchange não entram na fila.
2. `decode_envelope` despacha pelo formato da routing key:
   - `tenant.{app_id}.canonical` → `_decode_canonical`;
   - demais → contrato legado (`parse_routing_key`).
3. Mensagem canônica malformada levanta `ValueError`, é logada e sofre `ack`
   (não entra em loop de redelivery), igual ao contrato legado.
4. Dedup fica no store: índice único `(app_id, dev_eui, time, event_type)` +
   `ON CONFLICT DO NOTHING`. Reenvio pelo caminho legado e canônico não duplica
   linha nem fan-out.

## Mapeamento `CanonicalUplinkEvent` → `TelemetryItem`

| Canônico | TelemetryItem |
| --- | --- |
| `app_id` | `app_id` (validado contra a routing key) |
| `dev_eui` | `dev_eui` |
| `event` (`uplink`/`join`/`status`) | `event_type` (`uplink` → `up`, espelhando o legado; `join`/`status` iguais) |
| `timestamp` | `timestamp` (`parse_timestamp`) |
| `radio.rssi` / `radio.snr` | `rssi` / `snr` |
| `event_id` | `envelope_id` |
| `decoded` (dict ou null) | chaves do `payload` |
| `payload_raw` | `payload["payload_raw"]` |
| `provider` | `payload["provider"]` |
| `network_connection_id` | `payload["network_connection_id"]` |

`decoded` tem precedência sobre as chaves fixas? Não: `payload_raw`,
`provider` e `network_connection_id` são sobrescritos **depois** de
`decoded`, garantindo os campos de proveniência.

## Validação

Rejeitar (`ValueError`) quando:

- corpo não é objeto JSON;
- `app_id` do corpo diverge da routing key;
- `app_id` da routing key não é UUID;
- `event` não é `uplink`/`join`/`status`;
- `dev_eui` vazio ou ausente;
- `timestamp` ausente/malformado;
- `payload_raw` não é string;
- `decoded` presente e não é objeto;
- `radio` presente e não é objeto; `rssi`/`snr` com tipo inesperado.

## Configuração

Novas settings com defaults fixos (sem exigir env):

- `canonical_exchange = CANONICAL_EXCHANGE` (`linx.events`);
- `canonical_binding_key = "tenant.*.canonical"`.

`CENTRAL_EXCHANGES` continua opcional e não é necessário para o bridge.

## Fora de escopo

- Publisher canônico, formato do evento, fluxo legado.
- Provisionamento do `timescaledb-central` e deploy AWS.
- Retenção/consulta por provider (payload carrega `provider`).

## Testes

- decode canônico completo (payload, rádio, envelope id, timestamp).
- rejeições: app_id divergente, JSON inválido, `event` inválido, timestamp
  inválido, `decoded` não-objeto.
- bind: exchange `linx.events` declarado e fila ligada com
  `tenant.*.canonical`, convivendo com `CENTRAL_EXCHANGES`.
- legado continua passando nos testes existentes.
