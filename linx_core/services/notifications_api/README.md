# notifications_api

Serviço REST **interno** de alertas. O `control_api` chama o endpoint autenticado
depois de persistir um `Alert`; o serviço resolve o destino por aplicação e
dispara **Telegram** e/ou **e-mail (SMTP)**. Entrega é best-effort.

- Pacote: `notifications_api`
- Porta interna: `8000` (`expose`, não publicada no host)

## Estrutura

```
notifications_api/
├── Dockerfile
├── docker-entrypoint.sh
├── pyproject.toml
├── src/notifications_api/
│   ├── main.py         # create_app, /health, endpoint de disparo
│   ├── config.py       # NotificationSettings (apps, canais, SMTP/Telegram)
│   ├── dispatch.py     # resolve destino e dispara em paralelo
│   ├── telegram.py     # Telegram Bot API
│   ├── email.py        # SMTP
│   └── schemas.py      # NotificationRequest/Response
└── tests/
```

## Rotas

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET`  | `/health` | Health check sem dependências externas. |
| `POST` | `/api/v1/notifications/application` | Dispara o canal do `action_type` (`telegram`/`email`). Auth obrigatória: `Authorization: Bearer $NOTIFICATIONS_SERVICE_TOKEN`. |

Corpo: `application_id`, `message`, `subject` (opcional), `alert_id` (opcional),
`action_type` (opcional; ausente usa os canais da aplicação). Resposta traz
`delivered` e um resultado por canal (`ok`/`error`).

## Comportamento

- `Rule.action_type` manda no canal; `downlink` não notifica.
- Telegram e e-mail são disparados em paralelo (timeout por canal); falha de um
  não impede o outro.
- `NOTIFICATION_APPS` (JSON) define `channels` (allow-list), `telegram_chat_id`
  e `email_to` por `application_id`; campos ausentes caem no destino global.

## Configuração

| Variável | Uso |
| -------- | --- |
| `NOTIFICATIONS_SERVICE_TOKEN` | Bearer do endpoint (≥32 chars, obrigatório). |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_DEFAULT_CHAT_ID` / `TELEGRAM_API_BASE_URL` | Canal Telegram. |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` | Canal e-mail. |
| `SMTP_USE_TLS` / `SMTP_USE_SSL` | STARTTLS (587) ou TLS implícito (465). |
| `NOTIFICATION_APPS` | JSON por `application_id` com canais/destinos. |
| `NOTIFICATION_DEFAULT_CHANNELS` / `NOTIFICATION_DEFAULT_EMAIL_TO` | Destino global de fallback. |

## Execução

```bash
poetry install
poetry run uvicorn notifications_api.main:app --port 8001
```

## Testes

```bash
poetry run pytest    # sem Postgres; HTTP/SMTP são fakes
```
