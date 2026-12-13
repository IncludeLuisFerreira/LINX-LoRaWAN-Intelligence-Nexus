# Middleware

Serviços de middleware do LINX, em `middleware/services/`. Eles ficam entre a
rede LoRaWAN (ChirpStack/Mosquitto) e o plano de controle (`linx_core/`):

| Serviço | Transporte | Papel | Documentação |
| ------- | ---------- | ----- | ------------ |
| `routing` | MQTT TLS → AMQP | Ingestão de uplinks: valida e publica envelopes no RabbitMQ. | [`services/routing/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/middleware/services/routing/README.md) |
| `client_agent` | HTTP `:8001` | API por tenant: health local e identidade via JWT. | [`services/client_agent/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/middleware/services/client_agent/README.md) |

## Arquitetura de mensageria

```
ChirpStack → Mosquitto (8883/TLS)
           → routing
           → exchange topic "linx.telemetry.<app_id>" (RabbitMQ)
           → filas: telemetry_consumer, auditoria, central
```

O `routing` **não** usa um exchange único: publica em um exchange `topic`
durável por aplicação, `{RABBIT_EXCHANGE_PREFIX}.{app_id}` (prefix default
`linx.telemetry`). As filas de auditoria e central são ligadas a cada exchange
com binding `#`.

A persistência e a leitura da telemetria ficam no cliente:
[`client/services/telemetry_consumer`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/services/telemetry_consumer/README.md).

## `routing`

Consome `application/+/device/+/event/up` (QoS 1, ack manual, sessão
persistente), valida tópico/JSON/envelope e publica com routing key
`application.{app_id}.device.{dev_eui}.{event_type}`. A entrega é
**at-least-once**: o ack MQTT só ocorre após o publisher confirm do RabbitMQ.

- Envelope: `envelope_id`, `app_id`, `dev_eui`, `event_type`, `payload`,
  `timestamp` e, quando presentes, `rssi`/`snr`.
- Configuração: `MQTT_*`, `RABBIT_URL`, `RABBIT_EXCHANGE_PREFIX`,
  `RABBIT_AUDIT_QUEUE`, `RABBIT_CENTRAL_QUEUE`, `MAX_PAYLOAD_BYTES`.
- Detalhes completos: [`services/routing/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/middleware/services/routing/README.md).

## `client_agent`

API HTTP mínima por tenant. O `/health` é local (#336) e exige
`X-Service-Token` (#84); `/api/v1/agent/me` valida JWT RS256 (`type=access`)
emitido pelo `identity_api`. Não usa mais `agent_bridge`, não faz cache de
configuração e não roteia requisições de usuários.

- Endpoints: `GET /health` e `GET /api/v1/agent/me`.
- Configuração: `JWT_PUBLIC_KEY` e `SERVICE_TOKEN`.
- Detalhes completos:
  [`services/client_agent/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/middleware/services/client_agent/README.md).

## Rodar e testar (todos)

```bash
cd middleware
poetry install
poetry run task test    # pytest em client_agent e routing
poetry run task lint    # lint em client_agent e routing
```

Cada serviço também tem `pyproject.toml` próprio e roda isolado:

```bash
poetry -C services/routing run task test
poetry -C services/client_agent run task test
```
