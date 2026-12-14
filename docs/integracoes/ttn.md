# Integração TTN — MVP

Este guia cobre o teste ponta a ponta: criar a conexão TTN no LINX,
cadastrar um sensor e receber uplink no evento canônico.

## Pré-requisitos

- Aplicação TTN criada.
- API key da aplicação com permissão para ler/escrever a aplicação,
  devices e webhooks.
- `LINX_PUBLIC_BASE_URL` público, acessível pela TTN.
  TTN Cloud não alcança `localhost`; use deploy público ou túnel.
- Aplicação no LINX com ao menos um device profile ChirpStack.
- Conexão TTN marcada como default.

## 1. Configurar a conexão

```bash
curl -sS -X POST \
  "$LINX_API/apps/$LINX_APP_ID/network-connections" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "TTN MVP",
    "provider_type": "ttn",
    "is_default": true,
    "config": {
      "base_url": "https://eu1.cloud.thethings.network",
      "api_key": "NNSXS...",
      "application_id": "minha-app",
      "frequency_plan_id": "AU_915_928_FSB_2",
      "lorawan_version": "1.0.3",
      "lorawan_phy_version": "1.0.3-a"
    }
  }'
```

A resposta traz `ingest_token`. Guarde-o; ele não é exibido novamente.

O LINX registra na TTN o webhook `linx-<connection_id>` apontando para:

```text
{LINX_PUBLIC_BASE_URL}/api/v1/ingest/v1/ttn/{connection_id}
```

Header: `Authorization: Bearer <ingest_token>`.

## 2. Cadastrar o sensor

Use o endpoint externo existente. A conexão default será usada.

```bash
curl -sS -X POST "$LINX_API/apps/$LINX_APP_ID/devices" \
  -H "Authorization: Bearer $LINX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "dev_eui": "0011223344556677",
    "join_eui": "0000000000000000",
    "app_key": "00112233445566778899aabbccddeeff",
    "device_profile_id": "11111111-1111-1111-1111-111111111111",
    "nickname": "Sensor TTN 01",
    "sensor_type": "temperature"
  }'
```

O LINX cria o device nos quatro registries da TTN:

1. Identity Server
2. Join Server
3. Network Server
4. Application Server

## 3. Conferir na TTN

- Device aparece na aplicação TTN com o DevEUI informado.
- Webhook `linx-<connection_id>` aparece em Integrations → Webhooks.
- O device executa join OTAA com a AppKey configurada.

## 4. Uplink

Quando o sensor enviar um uplink, a TTN chama o webhook do LINX. O LINX:

1. autentica o token de ingestão;
2. valida que o `dev_eui` pertence à aplicação e à conexão;
3. normaliza o payload;
4. publica `CanonicalUplinkEvent` em `tenant.{app_id}.canonical`.

A telemetria fica disponível nos endpoints existentes de histórico e SSE.

## 5. Rotacionar token

Rotacione o token da conexão para atualizar automaticamente o header do
webhook na TTN:

```bash
curl -sS -X POST \
  "$LINX_API/apps/$LINX_APP_ID/network-connections/$CONNECTION_ID/rotate-ingest-token" \
  -H "Authorization: Bearer $LINX_API_KEY"
```

## Troubleshooting

| Sintoma | Causa provável |
|---|---|
| `422 LINX_PUBLIC_BASE_URL` | variável ausente ou inválida no control_api |
| `422` ao criar conexão | API key TTN sem permissão de webhook |
| `502` ao criar sensor | API key TTN sem permissão de device ou erro de API |
| `404 Connection not found` no ingest | `connection_id` do path errado |
| `404` no ingest | device não existe no LINX ou não pertence à conexão |
| `401` no ingest | token de ingestão inválido ou rotacionado |
| Webhook unhealthy na TTN | `LINX_PUBLIC_BASE_URL` inacessível pela internet |

## Limitações do MVP

- Webhook é por aplicação TTN, não por sensor.
- Remover sensor no LINX não remove o webhook da aplicação; uplinks do
  device passam a ser rejeitados com `404`.
- Troca de provedor de sensor existente exige excluir e recriar.
- Everynet e `generic_ingest` continuam somente ingestão.
