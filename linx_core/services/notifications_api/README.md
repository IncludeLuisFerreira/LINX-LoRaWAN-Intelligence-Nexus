# notifications_api

Serviço interno de **alertas**. Recebe uma solicitação autenticada do
`control_api` e entrega a mensagem por Telegram e/ou e-mail (SMTP).

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Framework | FastAPI + Uvicorn |
| Porta | `8000` interna, somente `expose` no Compose (sem porta no host) |
| Autenticação | `Authorization: Bearer $NOTIFICATIONS_SERVICE_TOKEN` |

## Responsabilidades

- Resolver o destino por `application_id` (`NOTIFICATION_APPS`) com fallback
  global.
- Disparar Telegram e e-mail em paralelo, isolando falhas por canal.
- Retornar `delivered` + resultado por canal.
- Nunca derrubar o chamador: entrega é *best-effort*.

## Endpoints

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/health` | `{"status":"ok"}` sem dependências externas. |
| `POST` | `/api/v1/notifications/application` | Dispara os canais da aplicação. |

Corpo da requisição:

```json
{
  "application_id": "<uuid>",
  "action_type": "telegram",
  "message": "texto do alerta",
  "subject": "opcional (e-mail)",
  "alert_id": "<uuid opcional>"
}
```

Resposta:

```json
{
  "application_id": "<uuid>",
  "delivered": true,
  "results": [{"channel": "telegram", "ok": true, "error": null}]
}
```

- `action_type` (`telegram`/`email`) é a autoridade do canal quando presente.
- Sem `action_type`, usa `NOTIFICATION_DEFAULT_CHANNELS`, filtrados pela
  allow-list `channels` da aplicação.
- Destinos: `telegram_chat_id`/`email_to` da aplicação ou os defaults globais.
- Resposta com `delivered=false` quando nenhum canal entrega.

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `NOTIFICATIONS_SERVICE_TOKEN` | Token Bearer compartilhado com o `control_api` (≥ 32 chars). | obrigatório |
| `TELEGRAM_BOT_TOKEN` | Token do bot. Sem ele, o canal Telegram falha em runtime. | — |
| `TELEGRAM_DEFAULT_CHAT_ID` | Chat de fallback. | — |
| `TELEGRAM_API_BASE_URL` / `TELEGRAM_TIMEOUT_SECONDS` | API e timeout do Telegram. | `https://api.telegram.org` / `8` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Servidor e remetente. | — / `587` |
| `SMTP_USE_TLS` (`SMTP_STARTTLS`) / `SMTP_USE_SSL` | STARTTLS ou TLS implícito. | `true` / `false` |
| `SMTP_TIMEOUT_SECONDS` | Timeout por operação de socket. | `8` |
| `NOTIFICATION_DEFAULT_CHANNELS` | Canais padrão quando não há `action_type`. | vazio |
| `NOTIFICATION_DEFAULT_EMAIL_TO` | Destinatários padrão. | vazio |
| `NOTIFICATION_APPS` | JSON por `application_id` com `channels`, `telegram_chat_id`, `email_to`. | `{}` |

## Como rodar e testar

```bash
poetry -C services/notifications_api install
poetry -C services/notifications_api run uvicorn notifications_api.main:app --port 8001

docker compose up -d notifications_api

# testes (sem Postgres; HTTP/SMTP são fakes)
poetry -C services/notifications_api run pytest
```

## Relações com outros serviços

- **control_api**: chama o endpoint após persistir um `Alert` (timeout padrão
  de 10 s). Marca `Alert.notified=true` apenas quando `delivered=true`.
- **Telegram / SMTP externos**: canais de entrega.
- Não usa Postgres, RabbitMQ nem Redis.
