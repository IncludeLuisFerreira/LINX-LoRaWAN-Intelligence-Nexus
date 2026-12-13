# Routing — ingestão MQTT → RabbitMQ

Serviço de ingestão de telemetria do LINX. Consome os uplinks publicados pelo
ChirpStack no broker MQTT (TLS, QoS 1), valida o tópico e o corpo e publica um
envelope JSON normalizado no exchange RabbitMQ de cada aplicação.

O `routing` **não** resolve tenant nem endpoint e **não** persiste dados: a
distribuição para os consumidores finais é feita por exchanges, filas e
bindings no RabbitMQ. A persistência fica a cargo do
[`telemetry_consumer`](../../../client/services/telemetry_consumer/README.md).

## Transporte e portas

| Direção | Transporte | Porta padrão | Uso |
| ------- | ---------- | ------------ | --- |
| Entrada | MQTT sobre TLS | `8883` | Inscrição nos uplinks do ChirpStack (`MQTT_BROKER_PORT`). |
| Saída | AMQP 0-9-1 | `5672` | Publicação nos exchanges de telemetria (`RABBIT_URL`). |

O serviço não expõe porta HTTP. O container roda `python -m routing.routing` e
não publica portas.

## Fluxo

```
ChirpStack → Mosquitto (TLS 8883)
           → routing (valida + enfileira)
           → exchange topic "linx.telemetry.<app_id>"
           → filas dos consumidores (telemetry_consumer, auditoria, central)
```

1. `MqttConsumer` assina `application/+/device/+/event/up` com sessão
   persistente (`clean_session=False`) e ack manual (`manual_ack=True`).
2. Cada mensagem é validada; as válidas entram numa `queue.Queue` limitada a
   1000 itens.
3. Uma thread publicadora monta a routing key e o envelope e publica no
   exchange do tenant com publisher confirms.
4. Só depois do confirm do RabbitMQ o ack MQTT é enviado. A entrega é
   **at-least-once**: mensagens sem ack são reentregues pelo broker, então os
   consumidores devem ser idempotentes.

## Routing key e exchanges

Routing key: `application.{app_id}.device.{dev_eui}.{event_type}`, extraída dos
segmentos do tópico MQTT consumido.

O publisher declara um exchange `topic` durável por aplicação:

```
{prefix}.{app_id}          # ex.: linx.telemetry.app1
```

com `prefix = RABBIT_EXCHANGE_PREFIX` (default `linx.telemetry`). Cada exchange
de tenant é ligado com binding `#` a duas filas duráveis, quando configuradas:

| Fila | Env | Default | Papel |
| ---- | --- | ------- | ----- |
| Auditoria | `RABBIT_AUDIT_QUEUE` | `linx.telemetry.audit` | Agrega toda a telemetria da plataforma. |
| Central | `RABBIT_CENTRAL_QUEUE` | `linx.telemetry.central` | Consumida pelo telemetry-edge. |

## Envelope normalizado

```json
{
  "envelope_id": "3f1c2a9e-8b7d-4c1a-9f0e-2d6b5a4c3e21",
  "app_id": "app1",
  "dev_eui": "devA",
  "event_type": "up",
  "payload": {"temperature": 25.5},
  "rssi": -70,
  "snr": 7.5,
  "timestamp": "2026-10-08T12:00:00Z"
}
```

- `envelope_id`: UUIDv4 gerado a cada publicação.
- `payload`: campo `object` do uplink ChirpStack.
- `timestamp`: campo `time`.
- `rssi`/`snr`: `rxInfo[0]`, incluídos apenas quando presentes.

Publicação com `content_type: application/json` e `delivery_mode: 2`
(persistente).

## Validação e erros

Descartadas com `warning`, sem derrubar o consumidor:

- tópico fora do formato `application/<app>/device/<dev>/event/<type>`;
- segmentos com caracteres fora de `[A-Za-z0-9_-]`;
- payload acima de `MAX_PAYLOAD_BYTES`;
- JSON inválido, não-UTF8, `NaN`/`Infinity` ou raiz não-objeto;
- `object` ausente/não-objeto ou `time` ausente/inválido;
- `deviceInfo.devEui`/`applicationId` divergentes do tópico.

Mensagens descartadas na validação recebem ack para não serem reentregues
indefinidamente. Se a publicação no RabbitMQ esgota as tentativas, a mensagem
MQTT permanece **sem ack** e é reentregue pelo broker. Falhas de conexão
MQTT/RabbitMQ usam backoff exponencial com jitter
(`*_CONNECT_BACKOFF_SECONDS` até `*_CONNECT_BACKOFF_MAX_SECONDS`).

## Configuração

| Variável | Default | Descrição |
| -------- | ------- | --------- |
| `MQTT_BROKER_HOST` | `localhost` | Host do broker MQTT. |
| `MQTT_BROKER_PORT` | `8883` | Porta TLS do broker. |
| `MQTT_TLS_ENABLED` | `true` | Habilita TLS de servidor no cliente MQTT. |
| `MQTT_CA_CERT` | vazio | CA do broker; vazio usa as CAs do sistema. |
| `MQTT_TOPIC` | `application/+/device/+/event/up` | Tópico de uplink assinado. |
| `MQTT_QOS` | `1` | QoS da inscrição. |
| `MQTT_CLIENT_ID` | `linx-routing` | Client ID MQTT. |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | vazio | Credenciais MQTT opcionais. |
| `MQTT_CONNECT_MAX_ATTEMPTS` | `5` | Tentativas de conexão MQTT. |
| `MQTT_CONNECT_BACKOFF_SECONDS` | `1.0` | Backoff inicial MQTT. |
| `MQTT_CONNECT_BACKOFF_MAX_SECONDS` | `30.0` | Teto do backoff MQTT. |
| `RABBIT_URL` | **obrigatório** | URL AMQP. Sem valor ou com `guest:guest` o serviço aborta no startup. |
| `RABBIT_EXCHANGE_PREFIX` | `linx.telemetry` | Prefixo do exchange por aplicação. |
| `RABBIT_AUDIT_QUEUE` | `linx.telemetry.audit` | Fila de auditoria; vazio desabilita. |
| `RABBIT_CENTRAL_QUEUE` | `linx.telemetry.central` | Fila central; vazio desabilita. |
| `RABBIT_CONNECT_MAX_ATTEMPTS` | `5` | Tentativas de conexão/publicação AMQP. |
| `RABBIT_CONNECT_BACKOFF_SECONDS` | `1.0` | Backoff inicial AMQP. |
| `RABBIT_CONNECT_BACKOFF_MAX_SECONDS` | `30.0` | Teto do backoff AMQP. |
| `MAX_PAYLOAD_BYTES` | `65536` | Cap de tamanho do payload MQTT. |

> A senha em `RABBIT_URL` precisa ser URL-encoded (`@` → `%40`, `:` → `%3A`,
> etc.).

## Como rodar

```bash
cd middleware/services/routing
poetry install
poetry run python -m routing.routing
```

Em dev, aponte `RABBIT_URL` para um RabbitMQ acessível e `MQTT_BROKER_HOST`
para o Mosquitto do stack (`infra/docker-compose.yml`). O compose de
integração (`tests/integration/telemetry/docker-compose.stack.yml`) sobe
`rabbitmq`, `timescaledb`, `routing` e `telemetry_consumer` juntos.

## Como testar

```bash
poetry run pytest                 # unitários
poetry run task test              # cobertura (pytest --cov)
poetry run task lint              # black + isort + mypy + flake8
```

Cobrem validação de tópico/JSON, envelope, publisher (confirms, bindings,
retry, reconexão), consumer (ack manual, TLS, backoff), orquestração e
shutdown.

## Docker

O `Dockerfile` usa a raiz do repositório como contexto (dependência de path
`linx_core/shared`):

```bash
docker build -f middleware/services/routing/Dockerfile -t linx-routing .
docker run --rm --env-file .env linx-routing
```

## Estrutura

| Arquivo | Responsabilidade |
| ------- | ---------------- |
| `src/routing/config.py` | `RoutingSettings` (MQTT, RabbitMQ, cap) via env. |
| `src/routing/consumer.py` | `MqttConsumer` (paho-mqtt, ack manual, enfileira). |
| `src/routing/validation.py` | Parse do tópico e validação do uplink. |
| `src/routing/envelope.py` | `build_envelope` e `routing_key`. |
| `src/routing/publisher.py` | `RabbitPublisher` (exchanges por tenant, confirms). |
| `src/routing/backoff.py` | Backoff exponencial com jitter. |
| `src/routing/routing.py` | `IngestService` — orquestra consumer e publisher. |
