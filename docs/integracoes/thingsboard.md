# Exportar Telemetria para ThingsBoard e Boards HTTP

O LINX continua sendo o cadastro/fonte da verdade dos sensores. O
`telemetry-edge` exporta cada evento armazenado para um sink HTTP
configurável.

## Modos

### `generic`

Envia o envelope LINX como JSON para `TELEMETRY_EXPORT_URL`:

```json
{
  "app_id": "00000000-0000-0000-0000-000000000000",
  "dev_eui": "0011223344556677",
  "event_type": "up",
  "payload": {"temperature": 23.5, "humidity": 61},
  "timestamp": "2026-12-13T12:00:00+00:00",
  "rssi": -87,
  "snr": 9.5,
  "envelope_id": "uuid"
}
```

Use para qualquer board que aceite webhook/HTTP JSON e faça o próprio
mapeamento.

### `thingsboard`

Envia para a API de telemetria por device do ThingsBoard:

```text
POST {TELEMETRY_EXPORT_URL}/api/v1/{device_token}/telemetry
```

```json
{
  "ts": 1797163200000,
  "values": {
    "temperature": 23.5,
    "humidity": 61,
    "rssi": -87,
    "snr": 9.5
  }
}
```

O `device_token` é o access token do device no ThingsBoard. O mapeamento
`dev_eui` → token fica em `TELEMETRY_EXPORT_DEVICE_TOKENS`.

## Configuração

```dotenv
TELEMETRY_EXPORT_URL=https://thingsboard.example.com
TELEMETRY_EXPORT_FORMAT=thingsboard
TELEMETRY_EXPORT_DEVICE_TOKENS={"0011223344556677":"TOKEN_DO_DEVICE"}
TELEMETRY_EXPORT_HEADERS={}
TELEMETRY_EXPORT_TIMEOUT_SECONDS=5
TELEMETRY_EXPORT_RETRY_ATTEMPTS=3
TELEMETRY_EXPORT_RETRY_BACKOFF_SECONDS=1
TELEMETRY_EXPORT_QUEUE_SIZE=1000
```

Para board genérico:

```dotenv
TELEMETRY_EXPORT_URL=https://board.example.com/ingest
TELEMETRY_EXPORT_FORMAT=generic
TELEMETRY_EXPORT_HEADERS={"X-Api-Key":"segredo"}
```

URL vazia desliga a exportação.

## ThingsBoard: passo a passo

1. Crie um device no ThingsBoard.
2. Copie o access token do device.
3. Descubra o `dev_eui` do sensor no LINX.
4. Monte o JSON `{"<dev_eui>":"<token>"}` em
   `TELEMETRY_EXPORT_DEVICE_TOKENS`.
5. Configure `TELEMETRY_EXPORT_URL` com a URL base do ThingsBoard.
6. Reinicie o `telemetry-edge`.
7. Envie um uplink e confira a telemetria no ThingsBoard.

## Gestão de sensores

A gestão continua na API externa do LINX:

- `GET /api/v1/ext/v1/apps/{app_id}/devices`
- `POST /api/v1/ext/v1/apps/{app_id}/devices`
- `DELETE /api/v1/ext/v1/apps/{app_id}/devices/{dev_eui}`
- `POST /api/v1/ext/v1/apps/{app_id}/devices/{dev_eui}/downlinks`

O ThingsBoard recebe telemetria; ele **não** é a fonte da verdade dos
sensores neste MVP.

## Limitações

- Exporter global por deploy, não por aplicação.
- Fila em memória: reinício do processo pode perder eventos ainda não
  enviados.
- ThingsBoard não recebe cadastro de devices automaticamente; o token
  precisa existir e ser mapeado.
- Para múltiplos boards simultâneos, será necessário evoluir para sinks
  configuráveis por aplicação.
