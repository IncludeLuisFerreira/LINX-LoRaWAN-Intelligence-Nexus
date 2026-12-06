# Issue #92 — Notifications Service (Telegram Bot API + SMTP) Design

## Contexto

A issue #92 (Sprint 6 · Aluno 2) pede um serviço de notificações para disparar
alertas por Telegram e e-mail, configurável por aplicação, no fluxo do UC08.
O repositório não possui `saas_backend/`; o backend foi reorganizado em
`linx_core/services/*` e `linx_core/shared/src/linx_shared/`. O fluxo atual já
persiste `Alert` no `control_api` via RPC `ReportViolation`, mas não envia
notificação.

## Objetivos

- Criar um microserviço `notifications_api` em
  `linx_core/services/notifications_api/`.
- Enviar Telegram via Bot API (`/bot{token}/sendMessage`) e e-mail via SMTP com
  TLS/STARTTLS, autenticação, timeout e erros claros sem vazar token.
- Resolver canal e destino por `application_id`, com fallback global.
- Disparar Telegram e e-mail de forma independente: falha de um canal não
  impede o outro e é registrada.
- Integrar o `control_api`: após persistir um `Alert`, chamar o serviço e
  marcar `Alert.notified=true` quando houver entrega em ao menos um canal.
- Cobrir config, Telegram, SMTP, dispatch e wiring com testes unitários.

## Não-objetivos

- Interface de UI para cadastrar destinos.
- Persistir configuração de notificação em banco (`Application.tags`).
- Fila/retry assíncrono durável para notificações.
- Envio de mídia, templates HTML, anexos ou múltiplos bots.
- Alterar o motor de regras do tenant.

## Abordagens consideradas

1. **Módulo no `linx_shared`** — reutilizável e sem deploy novo, mas adicionava
   cliente HTTP ao pacote compartilhado por todos os serviços.
2. **Módulo no `control_api`** — menor mudança, porém acoplava notificação ao
   plano de controle e não atendia à leitura de "serviço de notificações".
3. **Microserviço dedicado (escolhido)** — isolamento de credenciais de
   Telegram/SMTP, deploy e escala independentes, contrato HTTP interno claro.
   Custo: mais um processo, Dockerfile, env e wiring.

## Arquitetura

```
control_api (ReportViolation)
   │  POST /api/v1/notifications/application
   │  Authorization: Bearer <NOTIFICATIONS_SERVICE_TOKEN>
   ▼
notifications_api (FastAPI)
   ├─ resolve config por application_id (env JSON + fallback global)
   ├─ send_telegram()  -> httpx2 -> api.telegram.org
   └─ send_email()     -> smtplib -> SMTP
```

O contrato interno é HTTP síncrono com timeout curto. O `control_api` chama o
serviço como best-effort depois do commit do `Alert`; indisponibilidade do
serviço não derruba o RPC nem perde o alerta.

### Contrato HTTP

`POST /api/v1/notifications/application`

```json
{
  "application_id": "uuid",
  "action_type": "telegram",
  "message": "temperatura > 40",
  "subject": "Alerta LINX",
  "alert_id": "uuid"
}
```

`action_type ∈ {telegram, email}` é obrigatório no wiring. O `control_api`
não chama o serviço quando a regra é `downlink`.

Resposta `200`:

```json
{
  "application_id": "uuid",
  "delivered": true,
  "results": [
    {"channel": "telegram", "ok": true, "error": null},
    {"channel": "email", "ok": false, "error": "smtp unavailable"}
  ]
}
```

- `delivered` é `true` se o canal solicitado entregou.
- `action_type` é a autoridade do canal: `telegram` envia apenas Telegram,
  `email` envia apenas e-mail.
- Canal sem destino configurado retorna `ok=false` com erro explícito.
- `NOTIFICATION_APPS.channels`, quando não vazio, é uma allow-list: se o
  `action_type` não estiver nela, o canal é recusado com `ok=false` e erro
  explícito. Quando vazio/ausente, não restringe.
- Nenhum canal efetivo retorna `200`, `delivered=false` e `results=[]`, com
  log de warning.
- Payload inválido retorna `422`; token inválido/ausente retorna `401`.

`GET /health` responde `{"status":"ok"}` sem dependências externas.

### Autenticação

Token dedicado `NOTIFICATIONS_SERVICE_TOKEN`, obrigatório no startup
(`>=32` caracteres, sem placeholders conhecidos), comparado em tempo constante.
O `control_api` envia `Authorization: Bearer <token>`. O token não é o
`SERVICE_TOKEN` do plano de controle nem o `AGENT_REPORT_TOKEN`.

## Configuração

Config via `pydantic-settings`, carregando `linx_core/.env` por caminho
absoluto, com override por variáveis de ambiente.

| Variável | Uso | Default |
|---|---|---|
| `NOTIFICATIONS_SERVICE_TOKEN` | Auth do endpoint interno | obrigatório |
| `TELEGRAM_BOT_TOKEN` | Token do bot | vazio |
| `TELEGRAM_API_BASE_URL` | Base da API | `https://api.telegram.org` |
| `TELEGRAM_TIMEOUT_SECONDS` | Timeout HTTP | `10` |
| `TELEGRAM_DEFAULT_CHAT_ID` | Fallback global de chat | vazio |
| `SMTP_HOST` | Host SMTP | vazio |
| `SMTP_PORT` | Porta SMTP | `587` |
| `SMTP_USER` / `SMTP_PASSWORD` | Auth SMTP | vazio |
| `SMTP_FROM` | Remetente | vazio |
| `SMTP_USE_TLS` / `SMTP_STARTTLS` | STARTTLS (alias) | `true` |
| `SMTP_USE_SSL` / `SMTP_SSL` | TLS implícito (porta 465) | `false` |
| `SMTP_TIMEOUT_SECONDS` | Timeout SMTP | `10` |
| `NOTIFICATION_DEFAULT_CHANNELS` | Canais fallback | `[]` |
| `NOTIFICATION_DEFAULT_EMAIL_TO` | Destinatários fallback | `[]` |
| `NOTIFICATION_APPS` | Mapa JSON por aplicação | `{}` |

`NOTIFICATION_APPS`:

```json
{
  "<app-uuid>": {
    "channels": ["telegram", "email"],
    "telegram_chat_id": "123456",
    "email_to": ["cliente@example.com"]
  }
}
```

Regras de resolução:

- Com `action_type` presente (wiring): o canal é exatamente o `action_type`;
  `NOTIFICATION_APPS.channels`, se não vazio, funciona como allow-list.
- Sem `action_type` (chamada direta): usa `NOTIFICATION_DEFAULT_CHANNELS` da
  config global, filtrado pela allow-list da aplicação quando ela existe.
- App configurado: destino da aplicação; campo vazio ou ausente cai no global
  correspondente (`TELEGRAM_DEFAULT_CHAT_ID` / `NOTIFICATION_DEFAULT_EMAIL_TO`).
- App não configurado: usa os destinos globais.
- Destino de um canal habilitado sem valor efetivo gera erro daquele canal,
  sem impedir os demais.
- `SMTP_USE_TLS`/`SMTP_STARTTLS` habilitam STARTTLS; `SMTP_USE_SSL` habilita
  `SMTP_SSL` (TLS implícito).

Segredos usam `Field(repr=False)`; logs nunca incluem token, senha ou URL
completa do Telegram (o token faz parte do path). Erros de transporte são
sanitizados antes de log/raise.

## Componentes

### `notifications_api/config.py`
`NotificationSettings(Settings)` com:
- campos globais acima;
- `ApplicationNotificationConfig` (`channels`, `telegram_chat_id`, `email_to`);
- validação de `environment`, timeouts/porta positivos, canais válidos;
- validação de token de serviço no startup (obrigatório);
- prontidão de canais (token do bot, SMTP host/from) **não** derruba o
  startup: gera warning acionável e o canal falha apenas em runtime. Uma
  config ruim de e-mail não pode derrubar Telegram nem o serviço inteiro.

### `notifications_api/telegram.py`
`send_telegram(chat_id, message, *, settings=None, client=None)`:
- valida token/chat/mensagem não vazios;
- chama `POST {base}/bot{token}/sendMessage` com `chat_id` e `text`;
- aceita `httpx2.Client` injetado para testes;
- timeout configurável;
- `HTTPError` e status >=400 viram `NotificationDeliveryError` sanitizado.

### `notifications_api/email.py`
`send_email(to, subject, body, *, settings=None, smtp_factory=None)`:
- normaliza `str | list[str]`, remove duplicados/vazios;
- escolhe `smtplib.SMTP` ou `SMTP_SSL`, aplica STARTTLS quando configurado;
- autentica quando `SMTP_USER` existe;
- `sendmail(SMTP_FROM, recipients, mensagem)`;
- timeout e exceções SMTP viram `NotificationDeliveryError`.

### `notifications_api/dispatch.py`
- `resolve_notification_target(application_id, action_type, settings)` →
  canais e destinos.
- `notify_application(...)` dispara os canais em paralelo
  (`ThreadPoolExecutor(max_workers=2)`), captura falha por canal, registra log
  estruturado e devolve `DispatchResult`.
- Timeout por canal `8s`; timeout do client no `control_api` `10s`. Como o
  caller pode desistir antes do envio terminar, duplicidade em timeout é
  possível e tratada como best-effort; não há idempotência distribuída nesta
  issue.
- `DispatchResult`/`ChannelResult` são dataclasses serializáveis pelo schema
  Pydantic da API.

### `notifications_api/main.py`
- `create_app()` com middleware de request id compartilhado.
- Dependência de auth por bearer token em tempo constante.
- Rotas `/health` e `/api/v1/notifications/application`.
- `settings` singleton para dependências.

## Wiring no control_api

- `ControleSettings` ganha:
  - `notifications_api_url: str = ""` (vazio desabilita o wiring);
  - `notifications_service_token: str = Field(default="", repr=False)`;
  - `notifications_timeout_seconds: float = 10.0`.
- Novo `control_api/notifications_client.py` com `ApplicationNotifier`
  (Protocol) e `NotificationsClient` usando `httpx2`.
- `ControlAgentServicer` recebe `notifier: ApplicationNotifier | None`.
- Em `ReportViolation`, depois do commit do novo `Alert`:
  1. lê `rule.action_type`; se `downlink`, não chama o notificador;
  2. para `telegram`/`email`, chama `notifier.notify_application(...)` com
     `application_id`, `action_type`, mensagem e `alert_id`;
  3. se `delivered=True`, atualiza `Alert.notified=True` e faz commit;
  4. qualquer falha é logada e o RPC continua `Ack(ok=True)`.
- **Semântica de entrega:** best-effort. O alerta persistido é o sucesso do
  RPC; não há retry garantido. O reenvio só acontece de forma oportunista se o
  mesmo `violation_id` for reportado novamente com `Alert.notified=False`.
  `Ack(ok=True)` não promete notificação entregue.
- Sem `NOTIFICATIONS_API_URL`, o servicer usa `notifier=None` e o wiring fica
  desligado (testes e ambientes sem o serviço continuam funcionando).

## Deploy e configuração local

- `docker-compose.yml`: serviço `notifications_api` na rede interna, sem porta
  publicada no host, healthcheck em `/health`; `control_api` recebe
  `NOTIFICATIONS_API_URL=http://notifications_api:8000`.
- `linx_core/.env.example` documenta todas as variáveis com placeholders
  seguros; não há env file separado para o serviço porque `control_api` e
  `notifications_api` precisam do mesmo `NOTIFICATIONS_SERVICE_TOKEN`.
- `linx_core/.env` local recebe os valores reais/vazios, mas **não é
  commitado** (já é ignorado pelo Git).

## Testes

- `tests/test_config.py`: defaults, aliases TLS, parsing de
  `NOTIFICATION_APPS`, fallback, allow-list de canais e validações. Config de
  canal incompleta não deve falhar o startup.
- `tests/test_telegram.py`: `httpx2.MockTransport` cobre URL/método/body,
  sucesso, status 400, erro de transporte, timeout e ausência de token.
- `tests/test_email.py`: fake de `smtplib.SMTP`/`SMTP_SSL` cobre STARTTLS,
  TLS implícito, login, destinatários `str`/`list`, falha SMTP.
- `tests/test_dispatch.py`: `action_type` seleciona o canal, allow-list da
  aplicação, fallback global, Telegram ok + e-mail falhando (e vice-versa),
  nenhum canal, destino ausente e execução paralela.
- `tests/test_api.py`: health, auth 401, payload 422, `action_type` inválido,
  resposta parcial.
- `control_api/tests/test_notifications_client.py`: client HTTP, timeout,
  payload com `action_type` e resposta parcial.
- `control_api/tests/test_report_violation_notifications.py`: fake notifier,
  `Alert.notified` atualizado, falha não quebra RPC, `downlink` não notifica,
  deduplicação sem reenvio quando já notificado e retry oportunista quando
  `notified=False`.

## Segurança

- Token do Telegram e senha SMTP nunca em logs/repr; URL do Telegram
  sanitizada.
- Auth obrigatória no microserviço; comparação em tempo constante.
- Serviço sem porta pública no Compose.
- Mensagens limitadas no contrato (ex.: 4096 caracteres) para evitar abuso.
- Erros externos não retornam corpo cru de SMTP/Telegram ao cliente.

## Critérios de aceite mapeados

- `send_telegram` chama a Bot API corretamente.
- `send_email` envia via SMTP com TLS/STARTTLS.
- Configuração de canal/destino por aplicação com fallback global, respeitando
  `Rule.action_type` como autoridade do canal.
- Falha de um canal não derruba o outro e fica registrada.
- Wiring automático no `ReportViolation`, marcando `Alert.notified` quando
  houver entrega; falha de notificação não quebra o RPC (best-effort).

## Pendências / decisões deixadas ao builder

- Nomes finais de módulos e classes podem seguir o padrão dos serviços
  existentes, desde que os contratos acima sejam preservados.
- Retry durável de notificações fica para issue futura; nesta issue não há
  garantia de entrega. O reenvio por `ReportViolation` é apenas oportunista.
- Duplicidade em timeout é possível porque o caller pode desistir antes do
  envio terminar; não há idempotência distribuída nesta issue.
- A chamada do `control_api` é síncrona (timeout 10 s). Com o pool gRPC de 4
  workers, um `notifications_api` lento pode enfileirar `ReportViolation`;
  retry assíncrono/durable fica para issue futura.
- `SMTP_TIMEOUT_SECONDS` é por operação de socket; um envio completo pode
  ultrapassar o budget de 8 s. O `control_api` pode retornar `delivered=false`
  enquanto o e-mail ainda está em trânsito.
