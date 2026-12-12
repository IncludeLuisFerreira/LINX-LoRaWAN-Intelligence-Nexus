# Integração — Telemetria ponta-a-ponta

Verifica que uma telemetria percorre o caminho real até o que o frontend
consome:

```
mosquitto do infra (uplink MQTT) -> routing -> rabbitmq
  (exchange por tenant) -> telemetry_consumer (TimescaleDB + WebSocket)
```

Contratos do frontend cobertos: `GET /telemetry` (histórico REST) e
`WS /ws/telemetry/{app_id}` (tempo real, RNF-003).

## Montagem da stack

A suíte usa os **serviços reais**, mas em uma montagem própria de teste:

| Serviço | Origem |
|---|---|
| Mosquitto | `infra/docker-compose.yml` |
| RabbitMQ | `infra/docker-compose.base.yml` |
| `routing` | build de `middleware/services/routing/Dockerfile` |
| `telemetry_consumer` | build de `client/services/telemetry_consumer/Dockerfile` |
| TimescaleDB | imagem pública + `client/db/schema.sql` |

O arquivo que junta esses serviços é
`tests/integration/telemetry/docker-compose.stack.yml`. Ele **não substitui**
os composes de aplicação: apenas declara o conjunto que a suíte sobe, com
portas em offsets de teste e rede isolada.

O broker não tem listener plaintext na 1883: os probes usam `mosquitto_pub`
com `-p 8883 --cafile /mosquitto/certs/ca.crt` e o routing sobe com
`MQTT_TLS_ENABLED=true`. A suíte gera CA/certificado automaticamente (se ainda
não existirem) via `infra/scripts/gen-mosquitto-certs.sh`. Há também casos
negativos: 1883 rejeitada, CA não confiável e hostname divergente.

A stack roda na rede `lynx-it-network` (parametrizada por `LINX_NETWORK`),
separada do ambiente de desenvolvimento. As portas publicadas no host usam o
**mapa canônico único** (o mesmo de dev/produção), definidas no `test.env`:

- `RABBITMQ_AMQP_PORT=5672`
- `RABBITMQ_MGMT_PORT=15672`
- `MQTT_HOST_PORT=8883`

Como as portas são as canônicas, a suíte **não roda ao mesmo tempo** que a
stack de dev usando os mesmos serviços (RabbitMQ/Mosquitto).

O compose base lê essas variáveis; não há mais override de portas com
`!override`.

## Autenticação

O `telemetry_consumer` valida o WebSocket `/ws/telemetry/{app_id}` com um
ticket JWT RS256 `type=ws` recebido em `?ticket=`; o ticket é emitido pelo
`identity_api` para um usuário autenticado. A suíte gera um par RSA 2048
efêmero em memória e exporta a chave pública como `JWT_PUBLIC_KEY` para o
`telemetry_consumer` via compose (o `ConsumerSettings` normaliza o PEM vindo
como linha única com `\n`). Nenhuma chave é escrita em disco. O REST
`/telemetry` continua autenticado por `X-Service-Token` com
`TELEMETRY_SERVICE_TOKEN`. Ao subir a stack manualmente sem `JWT_PUBLIC_KEY`,
o serviço sobe com a chave vazia e o WebSocket falha fechado (`4401`); use
`tests/integration/run.sh` para o fluxo autenticado.

## Casos de teste

1. Uplink MQTT → WS em ≤ 2s + REST + TimescaleDB
2. Envelope AMQP → persistido + broadcast
3. Deduplicação por `(app_id, dev_eui, time, event_type)`
4. Payload inválido → não persiste (DLQ)
5. Regressão: `timestamp` string ISO aceito pelo consumer
6. TLS: conexão plaintext na 1883 é recusada
7. TLS: certificado de CA não confiável é recusado na 8883
8. TLS: hostname fora do SAN do certificado é recusado na 8883

## Rodar

```bash
make integration            # da raiz do repo
# ou
tests/integration/run.sh
```

Inspecionar a stack manualmente:

```bash
bash scripts/bootstrap-network.sh lynx-it-network
LINX_NETWORK=lynx-it-network docker compose -p lynx-integration \
  --env-file tests/integration/telemetry/test.env \
  -f tests/integration/telemetry/docker-compose.stack.yml \
  -f infra/docker-compose.base.yml \
  up -d --build --wait rabbitmq timescaledb telemetry_consumer routing
LINX_NETWORK=lynx-it-network docker compose -p lynx-integration ... ps
LINX_NETWORK=lynx-it-network docker compose -p lynx-integration ... down -v
```

O Mosquitto é gerenciado separadamente pelo projeto `lynx-integration-infra`,
usando `infra/docker-compose.yml` (a porta de teste vem de `MQTT_HOST_PORT` no
`test.env`). Ele sobe na mesma rede isolada.
