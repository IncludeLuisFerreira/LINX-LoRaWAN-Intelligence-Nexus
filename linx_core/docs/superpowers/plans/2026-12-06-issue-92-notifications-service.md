# Notifications Service (Telegram + SMTP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Criar o microserviço `notifications_api` (Telegram Bot API + SMTP) com configuração por aplicação e integrá-lo ao `ReportViolation` do `control_api`.

**Architecture:** Serviço FastAPI interno com endpoint autenticado por token, resolução de destino por aplicação a partir de `NOTIFICATION_APPS`, envio paralelo por canal e resposta por canal. O `control_api` chama o serviço após persistir o `Alert`, atualiza `Alert.notified` quando houver entrega e nunca falha o RPC por erro de notificação.

**Tech Stack:** Python 3.12, FastAPI 0.141.x, Uvicorn 0.52.x, pydantic-settings 2.15.x, httpx2 2.17.x, stdlib `smtplib`, SQLAlchemy 2.x, pytest, Docker Compose.

**Spec:** `linx_core/docs/superpowers/specs/2026-12-06-issue-92-notifications-service-design.md`

## Global Constraints

- Branch: `feat/92-notifications-service`, criada de `origin/develop` atualizado.
- Trabalhar no worktree `/tmp/opencode/linx-92-notifications`.
- Python `>=3.12,<4.0`; FastAPI `>=0.141.1,<0.142.0`; Uvicorn `>=0.52.4,<0.53.0`; httpx2 `>=2.17.0,<3.0.0`; pydantic `>=2.13.5,<3.0.0`; pydantic-settings `>=2.15.0,<3.0.0`.
- `Rule.action_type` é a autoridade do canal; `downlink` nunca notifica.
- Entrega best-effort: alerta persistido = `Ack(ok=True)`; falha de notificação só loga e deixa `Alert.notified=false`.
- Telegram e e-mail rodam em paralelo; timeout por canal `8s`, client `control_api` `10s`.
- `NOTIFICATIONS_SERVICE_TOKEN` é obrigatório no serviço; credenciais de canal ausentes não derrubam o startup.
- Nunca logar token do Telegram, senha SMTP ou URL completa do Telegram.
- `.env` real nunca é commitado; apenas `.env.example` e `notifications_api.env.example`.
- `git add` explícito, arquivo por arquivo; sem `git add .`, `git add -A` ou `git commit -a`.
- Commits Conventional Commits em português com `(#92)`.
- Lint obrigatório por pacote: `black --check src tests`, `isort --check-only src tests`, `flake8 src tests`, `mypy src tests`.
- Cobertura mínima de 70% nos pacotes alterados.

## Review Focus

- Regra `downlink` não pode gerar Telegram/e-mail.
- Falha de um canal não pode impedir a tentativa do outro nem derrubar o RPC.
- Token do Telegram e senha SMTP não podem aparecer em logs, repr ou erros.
- App sem config precisa cair no destino global; app com allow-list não pode enviar canal não permitido.
- Serviço de notificação indisponível não pode perder o `Alert` nem retornar `Ack` de falha.
- `Alert` já notificado não pode reenviar no retry de deduplicação.
- STARTTLS e TLS implícito não podem ser confundidos.

---

### Task 0: Registrar spec e plano

**Files:**
- Create: `linx_core/docs/superpowers/specs/2026-12-06-issue-92-notifications-service-design.md`
- Create: `linx_core/docs/superpowers/plans/2026-12-06-issue-92-notifications-service.md`

**Interfaces:**
- Consumes: design aprovado pelo usuário.
- Produces: spec e plano versionados na branch.

- [ ] **Step 1: Confirmar branch e estado**

Run: `git status --short && git log --oneline -1`
Expected: branch `feat/92-notifications-service`, apenas spec/plano untracked.

- [ ] **Step 2: Commitar spec e plano**

```bash
git add linx_core/docs/superpowers/specs/2026-12-06-issue-92-notifications-service-design.md \
  linx_core/docs/superpowers/plans/2026-12-06-issue-92-notifications-service.md
git commit -m "docs(notifications): registra spec e plano do serviço de notificações (#92)"
```

---

### Task 1: Scaffold do `notifications_api` + config

**Files:**
- Create: `linx_core/services/notifications_api/pyproject.toml`
- Create: `linx_core/services/notifications_api/src/notifications_api/__init__.py`
- Create: `linx_core/services/notifications_api/src/notifications_api/config.py`
- Create: `linx_core/services/notifications_api/tests/conftest.py`
- Create: `linx_core/services/notifications_api/tests/test_config.py`

**Interfaces:**
- Consumes: `linx_shared.core.config.Settings`, `require_secret`.
- Produces:
  - `NotificationChannel = Literal["telegram", "email"]`
  - `ApplicationNotificationConfig(channels: list[NotificationChannel], telegram_chat_id: str | None, email_to: list[str])`
  - `NotificationSettings` com `notifications_service_token`, `telegram_bot_token`, `telegram_api_base_url`, `telegram_timeout_seconds=8.0`, `telegram_default_chat_id`, `smtp_host`, `smtp_port=587`, `smtp_user`, `smtp_password`, `smtp_from`, `smtp_starttls=True`, `smtp_ssl=False`, `smtp_timeout_seconds=8.0`, `notification_default_channels`, `notification_default_email_to`, `notification_apps`.
  - `settings = NotificationSettings()`.

- [ ] **Step 1: Criar `pyproject.toml` do serviço**

Copiar o padrão de `linx_core/services/control_api/pyproject.toml`. Dependências runtime:
`linx-shared` path `../../shared` develop, `fastapi`, `uvicorn[standard]`, `httpx2`, `pydantic-settings`, `pydantic`.
Dev: `pytest`, `pytest-cov`, `black`, `isort`, `flake8`, `mypy`, `taskipy`.
`packages = [{include = "notifications_api", from = "src"}]`.
`testpaths = ["tests"]`, line length 79, taskipy `test = "pytest -s -x --cov=src -vv"`.

- [ ] **Step 2: Escrever os testes de config que falham**

```python
def test_defaults_and_service_token(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_port == 587
    assert settings.smtp_starttls is True
    assert settings.smtp_ssl is False
    assert settings.notification_apps == {}


def test_smtp_use_tls_alias_maps_to_starttls(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setenv("SMTP_USE_TLS", "false")
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_starttls is False


def test_parses_notification_apps_json(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setenv(
        "NOTIFICATION_APPS",
        '{"app-1":{"channels":["telegram"],"telegram_chat_id":"42"}}',
    )
    settings = NotificationSettings(_env_file=None)
    assert settings.notification_apps["app-1"].telegram_chat_id == "42"


def test_missing_channel_credentials_do_not_break_startup(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setenv("NOTIFICATION_APPS", '{"app-1":{"channels":["email"]}}')
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_host == ""


def test_rejects_short_service_token(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "short")
    with pytest.raises(ValueError, match="at least 32"):
        NotificationSettings(_env_file=None)
```

- [ ] **Step 3: Rodar e ver falhar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_config.py -q`
Expected: FAIL por `ModuleNotFoundError: notifications_api`.

- [ ] **Step 4: Implementar `config.py`**

- `_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"`.
- `ApplicationNotificationConfig` com `extra="forbid"`, validators para strip de `telegram_chat_id`, normalização de `email_to` (`str -> [str]`, dedupe, remove vazios) e de `channels`.
- `NotificationSettings(Settings)` com `model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", populate_by_name=True)`.
- `smtp_starttls = Field(default=True, validation_alias=AliasChoices("SMTP_STARTTLS", "SMTP_USE_TLS"))`.
- `smtp_ssl = Field(default=False, validation_alias=AliasChoices("SMTP_SSL", "SMTP_USE_SSL"))`.
- `notifications_service_token` com `repr=False` e validator `require_secret(..., min_length=32)`.
- Timeouts e porta com validator positivo/1..65535.
- `notification_default_channels` e `notification_default_email_to` como listas.
- Não validar presença de token/SMTP no startup.

- [ ] **Step 5: Rodar e ver passar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_config.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/notifications_api/pyproject.toml \
  linx_core/services/notifications_api/src/notifications_api/__init__.py \
  linx_core/services/notifications_api/src/notifications_api/config.py \
  linx_core/services/notifications_api/tests/conftest.py \
  linx_core/services/notifications_api/tests/test_config.py
git commit -m "feat(notifications): cria config do serviço de notificações (#92)"
```

---

### Task 2: Telegram sender

**Files:**
- Create: `linx_core/services/notifications_api/src/notifications_api/exceptions.py`
- Create: `linx_core/services/notifications_api/src/notifications_api/telegram.py`
- Create: `linx_core/services/notifications_api/tests/test_telegram.py`

**Interfaces:**
- Consumes: `NotificationSettings`.
- Produces:
  - `NotificationDeliveryError(channel: str, message: str)`
  - `NotificationConfigurationError(channel: str, message: str)`
  - `send_telegram(chat_id: str, message: str, *, settings: NotificationSettings | None = None, client: httpx2.Client | None = None) -> None`.

- [ ] **Step 1: Escrever os testes que falham**

```python
def _settings(**overrides):
    base = dict(
        notifications_service_token="t" * 32,
        telegram_bot_token="bot-secret",
        telegram_api_base_url="https://api.telegram.test",
    )
    base.update(overrides)
    return NotificationSettings(_env_file=None, **base)


def test_send_telegram_posts_chat_and_text():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["body"] = request.read().decode()
        return httpx2.Response(200, json={"ok": True})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    send_telegram("42", "alerta", settings=_settings(), client=client)

    assert captured["url"] == "https://api.telegram.test/botbot-secret/sendMessage"
    assert '"chat_id":"42"' in captured["body"].replace(" ", "")
    assert '"text":"alerta"' in captured["body"].replace(" ", "")


def test_send_telegram_http_error_is_sanitized():
    def handler(request):
        return httpx2.Response(400, json={"ok": False, "description": "bad"})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError) as exc:
        send_telegram("42", "alerta", settings=_settings(), client=client)
    assert "bot-secret" not in str(exc.value)


def test_send_telegram_transport_error_is_sanitized():
    def handler(request):
        raise httpx2.ConnectError("offline")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError):
        send_telegram("42", "alerta", settings=_settings(), client=client)


def test_send_telegram_requires_token_and_chat():
    with pytest.raises(NotificationConfigurationError):
        send_telegram("42", "alerta", settings=_settings(telegram_bot_token=""))
    with pytest.raises(NotificationConfigurationError):
        send_telegram("", "alerta", settings=_settings())
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_telegram.py -q`
Expected: FAIL por módulo `telegram` ausente.

- [ ] **Step 3: Implementar `exceptions.py` e `telegram.py`**

- URL: `f"{settings.telegram_api_base_url.rstrip('/')}/bot{token}/sendMessage"`.
- Payload `{"chat_id": chat_id, "text": message}`.
- Usar `client.post(url, json=payload, timeout=settings.telegram_timeout_seconds)`; se `client is None`, abrir `httpx2.Client`.
- Status >= 400 ou `json().get("ok") is False` -> `NotificationDeliveryError`.
- `httpx2.HTTPError` -> `NotificationDeliveryError` com tipo da exceção, sem `str(exc)`.
- Sanitizar qualquer mensagem substituindo o token por `***`.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_telegram.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/notifications_api/src/notifications_api/exceptions.py \
  linx_core/services/notifications_api/src/notifications_api/telegram.py \
  linx_core/services/notifications_api/tests/test_telegram.py
git commit -m "feat(notifications): envia mensagens via Telegram Bot API (#92)"
```

---

### Task 3: SMTP sender

**Files:**
- Create: `linx_core/services/notifications_api/src/notifications_api/email.py`
- Create: `linx_core/services/notifications_api/tests/test_email.py`

**Interfaces:**
- Consumes: `NotificationSettings`, `NotificationDeliveryError`, `NotificationConfigurationError`.
- Produces: `send_email(to: str | list[str], subject: str, body: str, *, settings: NotificationSettings | None = None, smtp_factory: Callable[..., smtplib.SMTP] | None = None) -> None`.

- [ ] **Step 1: Escrever os testes que falham**

```python
class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.logged_in = None
        self.sent = None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def starttls(self):
        self.started_tls = True

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, message):
        self.sent = message


def _settings(**overrides):
    base = dict(
        notifications_service_token="t" * 32,
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_from="linx@test",
        smtp_user="user",
        smtp_password="secret",
    )
    base.update(overrides)
    return NotificationSettings(_env_file=None, **base)


def test_send_email_uses_starttls_login_and_recipients():
    FakeSMTP.instances.clear()
    send_email(
        ["a@test", "b@test"],
        "Assunto",
        "Corpo",
        settings=_settings(),
        smtp_factory=FakeSMTP,
    )
    smtp = FakeSMTP.instances[0]
    assert smtp.started_tls is True
    assert smtp.logged_in == ("user", "secret")
    assert smtp.sent["To"] == "a@test, b@test"


def test_send_email_ssl_skips_starttls():
    FakeSMTP.instances.clear()
    send_email(
        "a@test",
        "Assunto",
        "Corpo",
        settings=_settings(smtp_ssl=True, smtp_starttls=False),
        smtp_factory=FakeSMTP,
    )
    assert FakeSMTP.instances[0].started_tls is False


def test_send_email_requires_host_and_from():
    with pytest.raises(NotificationConfigurationError):
        send_email("a@test", "s", "b", settings=_settings(smtp_host=""), smtp_factory=FakeSMTP)
    with pytest.raises(NotificationConfigurationError):
        send_email("a@test", "s", "b", settings=_settings(smtp_from=""), smtp_factory=FakeSMTP)


def test_send_email_smtp_error_is_delivery_error():
    class BrokenSMTP(FakeSMTP):
        def send_message(self, message):
            raise smtplib.SMTPException("boom")

    with pytest.raises(NotificationDeliveryError):
        send_email("a@test", "s", "b", settings=_settings(), smtp_factory=BrokenSMTP)
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_email.py -q`
Expected: FAIL por módulo `email` ausente.

- [ ] **Step 3: Implementar `email.py`**

- Normalizar destinatários, remover vazios/duplicados; lista vazia -> `NotificationConfigurationError`.
- Exigir `smtp_host`, `smtp_from`.
- Montar `EmailMessage` com `From`, `To`, `Subject` e `set_content(body)`.
- `smtp_cls = smtplib.SMTP_SSL if settings.smtp_ssl else smtplib.SMTP`.
- `factory = smtp_factory or smtp_cls`; usar `with factory(host, port, timeout=...) as smtp`.
- Aplicar `starttls()` somente quando `smtp_starttls and not smtp_ssl`.
- Login somente se `smtp_user`; `send_message`.
- `smtplib.SMTPException`/`OSError` -> `NotificationDeliveryError`.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_email.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/notifications_api/src/notifications_api/email.py \
  linx_core/services/notifications_api/tests/test_email.py
git commit -m "feat(notifications): envia e-mail via SMTP com TLS (#92)"
```

---

### Task 4: Resolução por aplicação + dispatch paralelo

**Files:**
- Create: `linx_core/services/notifications_api/src/notifications_api/dispatch.py`
- Create: `linx_core/services/notifications_api/tests/test_dispatch.py`

**Interfaces:**
- Consumes: `NotificationSettings`, `send_telegram`, `send_email`, `NotificationDeliveryError`, `NotificationConfigurationError`.
- Produces:
  - `NotificationTarget(channels: tuple[NotificationChannel, ...], telegram_chat_id: str | None, email_to: tuple[str, ...], blocked_reason: str | None = None)`
  - `ChannelResult(channel: str, ok: bool, error: str | None = None)`
  - `DispatchResult(application_id: str, delivered: bool, results: list[ChannelResult])`
  - `resolve_notification_target(application_id: str, action_type: NotificationChannel | None, settings: NotificationSettings) -> NotificationTarget`
  - `notify_application(application_id: str, message: str, *, action_type: NotificationChannel | None = None, subject: str | None = None, alert_id: str | None = None, settings: NotificationSettings | None = None, telegram_sender=send_telegram, email_sender=send_email) -> DispatchResult`.

- [ ] **Step 1: Escrever os testes que falham**

```python
def test_action_type_selects_single_channel_and_app_destination():
    settings = NotificationSettings(
        _env_file=None,
        notifications_service_token="t" * 32,
        notification_apps={"app-1": {"channels": ["telegram", "email"], "telegram_chat_id": "42", "email_to": ["a@test"]}},
    )
    target = resolve_notification_target("app-1", "telegram", settings)
    assert target.channels == ("telegram",)
    assert target.telegram_chat_id == "42"


def test_missing_app_falls_back_to_global_destinations():
    settings = NotificationSettings(
        _env_file=None,
        notifications_service_token="t" * 32,
        telegram_default_chat_id="99",
        notification_default_email_to=["ops@test"],
    )
    target = resolve_notification_target("missing", "email", settings)
    assert target.email_to == ("ops@test",)


def test_app_allow_list_blocks_channel():
    settings = NotificationSettings(
        _env_file=None,
        notifications_service_token="t" * 32,
        notification_apps={"app-1": {"channels": ["telegram"], "telegram_chat_id": "42"}},
    )
    target = resolve_notification_target("app-1", "email", settings)
    assert target.blocked_reason is not None


def test_dispatch_keeps_going_when_one_channel_fails():
    calls = []

    def telegram_ok(**kwargs):
        calls.append("telegram")

    def email_fail(**kwargs):
        calls.append("email")
        raise NotificationDeliveryError("email", "smtp down")

    settings = NotificationSettings(
        _env_file=None,
        notifications_service_token="t" * 32,
        notification_default_channels=["telegram", "email"],
        telegram_default_chat_id="42",
        notification_default_email_to=["a@test"],
    )
    result = notify_application(
        "app-1", "alerta", settings=settings,
        telegram_sender=telegram_ok, email_sender=email_fail,
    )
    assert result.delivered is True
    assert sorted(calls) == ["email", "telegram"]
    assert {r.channel: r.ok for r in result.results} == {
        "telegram": True,
        "email": False,
    }


def test_dispatch_runs_channels_in_parallel():
    barrier = threading.Barrier(2, timeout=2)

    def telegram_ok(**kwargs):
        barrier.wait()

    def email_ok(**kwargs):
        barrier.wait()

    settings = NotificationSettings(
        _env_file=None,
        notifications_service_token="t" * 32,
        notification_default_channels=["telegram", "email"],
        telegram_default_chat_id="42",
        notification_default_email_to=["a@test"],
    )
    result = notify_application(
        "app-1", "alerta", settings=settings,
        telegram_sender=telegram_ok, email_sender=email_ok,
    )
    assert result.delivered is True
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_dispatch.py -q`
Expected: FAIL por módulo `dispatch` ausente.

- [ ] **Step 3: Implementar `dispatch.py`**

- Normalizar `application_id` para string stripped/lower.
- `action_type` presente: canal único; aplicar allow-list de `ApplicationNotificationConfig.channels` quando não vazia.
- Sem `action_type`: `settings.notification_default_channels`.
- Destinos: app -> global -> `None`/lista vazia.
- `notify_application` monta jobs e executa com `ThreadPoolExecutor(max_workers=2)`; cada worker captura `NotificationDeliveryError`/`Exception`, loga e devolve `ChannelResult(ok=False)`.
- Telegram sem chat ou e-mail sem destinatários -> `ChannelResult(ok=False, error=...)`.
- `subject` default `"Alerta LINX"`; `body` da mensagem inclui `subject` e `message`.
- Logar `application_id`, `channel`, `ok`, `alert_id`; nunca token/senha.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_dispatch.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/notifications_api/src/notifications_api/dispatch.py \
  linx_core/services/notifications_api/tests/test_dispatch.py
git commit -m "feat(notifications): resolve destino por aplicação e dispara canais (#92)"
```

---

### Task 5: API FastAPI autenticada

**Files:**
- Create: `linx_core/services/notifications_api/src/notifications_api/schemas.py`
- Create: `linx_core/services/notifications_api/src/notifications_api/main.py`
- Create: `linx_core/services/notifications_api/tests/test_api.py`

**Interfaces:**
- Consumes: `NotificationSettings`, `notify_application`, `DispatchResult`.
- Produces:
  - `NotificationRequest`, `ChannelResultResponse`, `NotificationResponse`.
  - `require_service_token(authorization: str | None = Header(default=None)) -> None`.
  - `app = create_app()`.
  - `GET /health`, `POST /api/v1/notifications/application`.

- [ ] **Step 1: Escrever os testes que falham**

```python
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "notifications_service_token", "t" * 32)
    monkeypatch.setattr(settings, "notification_default_channels", ["telegram"])
    monkeypatch.setattr(settings, "telegram_default_chat_id", "42")
    return TestClient(app)


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_requires_bearer_token(client):
    response = client.post("/api/v1/notifications/application", json={})
    assert response.status_code == 401


def test_rejects_invalid_action_type(client, monkeypatch):
    monkeypatch.setattr("notifications_api.main.notify_application", lambda **kwargs: None)
    response = client.post(
        "/api/v1/notifications/application",
        headers={"Authorization": f"Bearer {'t' * 32}"},
        json={"application_id": str(uuid4()), "action_type": "downlink", "message": "x"},
    )
    assert response.status_code == 422


def test_returns_per_channel_results(client, monkeypatch):
    result = DispatchResult(
        application_id="app-1",
        delivered=True,
        results=[ChannelResult("telegram", True)],
    )
    monkeypatch.setattr("notifications_api.main.notify_application", lambda **kwargs: result)
    response = client.post(
        "/api/v1/notifications/application",
        headers={"Authorization": f"Bearer {'t' * 32}"},
        json={"application_id": str(uuid4()), "action_type": "telegram", "message": "x"},
    )
    assert response.status_code == 200
    assert response.json()["delivered"] is True


def test_returns_partial_failure(client, monkeypatch):
    result = DispatchResult(
        application_id="app-1",
        delivered=True,
        results=[
            ChannelResult("telegram", True),
            ChannelResult("email", False, "smtp down"),
        ],
    )
    monkeypatch.setattr("notifications_api.main.notify_application", lambda **kwargs: result)
    response = client.post(
        "/api/v1/notifications/application",
        headers={"Authorization": f"Bearer {'t' * 32}"},
        json={"application_id": str(uuid4()), "message": "x"},
    )
    assert response.status_code == 200
    assert response.json()["results"][1]["ok"] is False
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_api.py -q`
Expected: FAIL por módulo `main` ausente.

- [ ] **Step 3: Implementar `schemas.py` e `main.py`**

- `NotificationRequest` com `extra="forbid"`, `application_id: UUID4`, `action_type: Literal["telegram", "email"] | None = None`, `message: str = Field(min_length=1, max_length=4096)`, `subject: str | None = Field(default=None, max_length=200)`, `alert_id: UUID4 | None = None`.
- Auth: header `Authorization`, prefixo `Bearer `, `secrets.compare_digest`; 401 com `Not authorized`.
- Handler chama `notify_application(str(payload.application_id), payload.message, action_type=payload.action_type, subject=payload.subject, alert_id=str(payload.alert_id) if payload.alert_id else None)`.
- `create_app()` com `configure_logging("notifications-api", fallback_to_text=True)`, request id middleware, `/health`.
- No startup, logar warning para canal configurado sem credencial (`telegram` sem bot token; `email` sem SMTP host/from), sem abortar.
- `app = create_app()`.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/notifications_api run pytest tests/test_api.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/notifications_api/src/notifications_api/schemas.py \
  linx_core/services/notifications_api/src/notifications_api/main.py \
  linx_core/services/notifications_api/tests/test_api.py
git commit -m "feat(notifications): expõe endpoint interno autenticado (#92)"
```

---

### Task 6: Empacotamento, Compose e configuração de ambiente

**Files:**
- Create: `linx_core/services/notifications_api/Dockerfile`
- Create: `linx_core/notifications_api.env.example`
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`
- Modify: `linx_core/pyproject.toml`
- Modify: `.github/workflows/backend-ci.yml`
- Modify: `linx_core/README.md`

**Interfaces:**
- Consumes: serviço implementado.
- Produces: serviço `notifications_api` no Compose, variáveis documentadas e CI cobrindo o pacote.

- [ ] **Step 1: Criar Dockerfile**

Seguir `control_api/Dockerfile`: builder com Python 3.12, Poetry 2.4.1, copiar `shared` e `services/notifications_api`, instalar sem dev; runtime com user `appuser`, `PYTHONPATH=/app/services/notifications_api/src:/app/shared/src`, `EXPOSE 8000`, `CMD ["uvicorn", "notifications_api.main:app", "--host", "0.0.0.0", "--port", "8000"]`.

- [ ] **Step 2: Adicionar serviço no Compose**

```yaml
  notifications_api:
    build:
      context: .
      dockerfile: services/notifications_api/Dockerfile
    restart: unless-stopped
    env_file:
      - .env
      - path: notifications_api.env
        required: false
    expose:
      - "8000"
    networks:
      - default
      - linx-network
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
```

Adicionar em `control_api.environment`:

```yaml
      - NOTIFICATIONS_API_URL=http://notifications_api:8000
      - NOTIFICATIONS_SERVICE_TOKEN=${NOTIFICATIONS_SERVICE_TOKEN:?NOTIFICATIONS_SERVICE_TOKEN must be set}
      - NOTIFICATIONS_TIMEOUT_SECONDS=${NOTIFICATIONS_TIMEOUT_SECONDS:-10}
```

Adicionar `notifications_api` em `control_api.depends_on` com `condition: service_started`.

- [ ] **Step 3: Documentar variáveis**

Em `linx_core/.env.example`, adicionar bloco comentado com:
`NOTIFICATIONS_SERVICE_TOKEN=change-me-in-production`, `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_DEFAULT_CHAT_ID=`, `TELEGRAM_API_BASE_URL=https://api.telegram.org`, `TELEGRAM_TIMEOUT_SECONDS=8`, `SMTP_HOST=`, `SMTP_PORT=587`, `SMTP_USER=`, `SMTP_PASSWORD=`, `SMTP_FROM=`, `SMTP_USE_TLS=true`, `SMTP_USE_SSL=false`, `SMTP_TIMEOUT_SECONDS=8`, `NOTIFICATION_DEFAULT_CHANNELS=[]`, `NOTIFICATION_DEFAULT_EMAIL_TO=[]`, `NOTIFICATION_APPS={}`.
Em `linx_core/notifications_api.env.example`, repetir apenas o bloco de segredos/canais com comentários.

- [ ] **Step 4: Atualizar task runner, CI e README**

- `linx_core/pyproject.toml`: incluir `poetry -C services/notifications_api run pytest` no task `test`.
- `.github/workflows/backend-ci.yml`: adicionar `services/notifications_api` nas duas matrizes e no bloco de `poetry install`.
- `linx_core/README.md`: seção curta de como rodar/testar o serviço e o contrato do endpoint.

- [ ] **Step 5: Validar configuração**

Run: `docker compose -f linx_core/docker-compose.yml config --quiet`
Expected: sem erro (variáveis obrigatórias podem ser supridas por `.env` local; se faltar, documentar no relatório).

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/notifications_api/Dockerfile \
  linx_core/notifications_api.env.example \
  linx_core/docker-compose.yml \
  linx_core/.env.example \
  linx_core/pyproject.toml \
  .github/workflows/backend-ci.yml \
  linx_core/README.md
git commit -m "chore(notifications): empacota serviço, Compose e CI (#92)"
```

---

### Task 7: Client HTTP no `control_api`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/notifications_client.py`
- Create: `linx_core/services/control_api/tests/test_notifications_client.py`
- Modify: `linx_core/services/control_api/src/control_api/config.py`
- Modify: `linx_core/services/control_api/pyproject.toml`

**Interfaces:**
- Consumes: `ControleSettings`, `require_secret`.
- Produces:
  - `ApplicationNotifier` Protocol com `notify_application(*, application_id: str, action_type: str, message: str, alert_id: str | None = None, subject: str | None = None) -> bool`.
  - `NotificationsClient(base_url: str, service_token: str, timeout: float = 10.0, client: httpx2.Client | None = None)` com `notify_application(...) -> bool` e `close() -> None`.
  - `ensure_notifications_configured(settings: ControleSettings) -> None`.
  - `ControleSettings.notifications_api_url`, `.notifications_service_token`, `.notifications_timeout_seconds`.

- [ ] **Step 1: Escrever os testes que falham**

```python
def _client(handler):
    return NotificationsClient(
        "http://notifications:8000",
        "t" * 32,
        timeout=10.0,
        client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def test_posts_action_type_and_bearer_token():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = request.read().decode()
        return httpx2.Response(200, json={"delivered": True, "results": []})

    assert _client(handler).notify_application(
        application_id="app-1",
        action_type="telegram",
        message="alerta",
        alert_id="alert-1",
    ) is True
    assert captured["url"] == "http://notifications:8000/api/v1/notifications/application"
    assert captured["auth"] == f"Bearer {'t' * 32}"
    assert '"action_type":"telegram"' in captured["body"].replace(" ", "")


def test_returns_false_on_http_error():
    client = _client(lambda request: httpx2.Response(503, text="down"))
    assert client.notify_application(
        application_id="app-1", action_type="email", message="x"
    ) is False


def test_returns_false_on_transport_error():
    def handler(request):
        raise httpx2.ConnectError("offline")

    client = _client(handler)
    assert client.notify_application(
        application_id="app-1", action_type="email", message="x"
    ) is False


def test_requires_token_when_url_configured(jwt_public_key):
    settings = ControleSettings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@db/db",
        jwt_public_key=jwt_public_key,
        notifications_api_url="http://notifications:8000",
        notifications_service_token="",
    )
    with pytest.raises(RuntimeError, match="NOTIFICATIONS_SERVICE_TOKEN"):
        ensure_notifications_configured(settings)
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_notifications_client.py -q`
Expected: FAIL por módulo `notifications_client` ausente.

- [ ] **Step 3: Implementar config e client**

- `ControleSettings`: `notifications_api_url: str = ""`, `notifications_service_token: str = Field(default="", repr=False)`, `notifications_timeout_seconds: float = 10.0`; validator de URL (strip, `rstrip("/")`) e timeout positivo.
- `ensure_notifications_configured`: se URL vazia, retorna; senão `require_secret("NOTIFICATIONS_SERVICE_TOKEN", token, min_length=32)` e converte `ValueError` em `RuntimeError`.
- `NotificationsClient` usa `httpx2.Client(timeout=timeout)` quando não injetado; `notify_application` monta payload, envia Bearer, retorna `bool(data.get("delivered"))`; qualquer `httpx2.HTTPError`, status >=400 ou JSON inválido -> log warning e `False`.
- Logar `application_id`, `action_type`, `alert_id`, status; nunca token.
- `pyproject.toml`: mover/adicionar `httpx2` como dependência runtime.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_notifications_client.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/notifications_client.py \
  linx_core/services/control_api/src/control_api/config.py \
  linx_core/services/control_api/tests/test_notifications_client.py \
  linx_core/services/control_api/pyproject.toml
git commit -m "feat(control_api): adiciona client do serviço de notificações (#92)"
```

---

### Task 8: Wiring no `ReportViolation`

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/grpc_server.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Create: `linx_core/services/control_api/tests/test_report_violation_notifications.py`

**Interfaces:**
- Consumes: `ApplicationNotifier`, `NotificationsClient`, `ensure_notifications_configured`, `ControleSettings`.
- Produces:
  - `ControlAgentServicer(session_factory, notifier: ApplicationNotifier | None = None)`.
  - `ReportViolation` notifica apenas `telegram`/`email`, atualiza `Alert.notified` quando `delivered=True`, e mantém `Ack(ok=True)` em falha.
  - `main.lifespan` constrói `NotificationsClient` quando `NOTIFICATIONS_API_URL` está configurado e fecha no shutdown.

- [ ] **Step 1: Escrever os testes que falham**

No novo arquivo, definir helpers locais `_make_rule(db_session, action_type="telegram")`,
`_violation(rule)`, `_metadata()` e `_stub(target)` seguindo
`tests/test_report_violation_grpc.py`; não reutilizar o `_make_rule` antigo,
que não aceita `action_type`.

```python
class FakeNotifier:
    def __init__(self, delivered=True, error=None):
        self.delivered = delivered
        self.error = error
        self.calls = []

    def notify_application(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.delivered


def _grpc_server_with_notifier(db_session, notifier):
    from control_api.grpc_server import ControlAgentServicer, create_grpc_server

    servicer = ControlAgentServicer(
        session_factory=lambda: db_session, notifier=notifier
    )
    server = create_grpc_server(servicer, host="127.0.0.1", port=0, auth_token=VALID_TOKEN)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, f"127.0.0.1:{port}"


def test_report_violation_notifies_and_marks_alert(db_session):
    rule = _make_rule(db_session)  # action_type="telegram"
    notifier = FakeNotifier(delivered=True)
    server, target = _grpc_server_with_notifier(db_session, notifier)
    try:
        _stub(target).ReportViolation(_violation(rule), metadata=_metadata())
    finally:
        server.stop(0)
    alert = db_session.query(Alert).first()
    assert alert.notified is True
    assert notifier.calls[0]["action_type"] == "telegram"


def test_downlink_rule_does_not_notify(db_session):
    rule = _make_rule(db_session, action_type="downlink")
    notifier = FakeNotifier()
    server, target = _grpc_server_with_notifier(db_session, notifier)
    try:
        _stub(target).ReportViolation(_violation(rule), metadata=_metadata())
    finally:
        server.stop(0)
    assert notifier.calls == []


def test_notification_failure_does_not_break_rpc(db_session):
    rule = _make_rule(db_session)
    notifier = FakeNotifier(error=RuntimeError("boom"))
    server, target = _grpc_server_with_notifier(db_session, notifier)
    try:
        ack = _stub(target).ReportViolation(_violation(rule), metadata=_metadata())
    finally:
        server.stop(0)
    assert ack.ok is True
    assert db_session.query(Alert).first().notified is False


def test_already_notified_alert_is_not_resent(db_session):
    rule = _make_rule(db_session)
    notifier = FakeNotifier(delivered=True)
    server, target = _grpc_server_with_notifier(db_session, notifier)
    try:
        violation = _violation(rule)
        _stub(target).ReportViolation(violation, metadata=_metadata())
        _stub(target).ReportViolation(violation, metadata=_metadata())
    finally:
        server.stop(0)
    assert len(notifier.calls) == 1
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_report_violation_notifications.py -q`
Expected: FAIL por `notifier` não aceito / notification não chamada.

- [ ] **Step 3: Implementar wiring**

- `ControlAgentServicer.__init__(self, session_factory, notifier=None)`.
- Helper `_notify_and_mark(session, alert, rule, message)`:
  - retorna imediatamente se `notifier is None` ou `rule.action_type not in {"telegram", "email"}`;
  - chama `notifier.notify_application(application_id=str(rule.application_id), action_type=rule.action_type, message=message, alert_id=str(alert.id))`;
  - em `Exception`, loga e não propaga;
  - se `delivered`, `alert.notified=True` e `session.commit()` com `SQLAlchemyError` logado e rollback.
- No caminho de novo alert: após `session.commit()`, chamar helper.
- No caminho de alerta existente: se `notified=False`, buscar `Rule`, chamar helper e retornar `Ack(ok=True)`; se `notified=True`, retornar sem notificar.
- `main.lifespan`: construir `notifier = None`; se `settings.notifications_api_url`:
  `ensure_notifications_configured(settings)`, `notifier = NotificationsClient(...)`, logar enabled; senão logar disabled.
  Passar `notifier=notifier` ao servicer; fechar no `finally` se existir.

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_report_violation_notifications.py tests/test_report_violation_grpc.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/grpc_server.py \
  linx_core/services/control_api/src/control_api/main.py \
  linx_core/services/control_api/tests/test_report_violation_notifications.py
git commit -m "feat(control_api): dispara notificação no ReportViolation (#92)"
```

---

### Task 9: Validação final, docs e revisão

**Files:**
- Modify: `linx_core/README.md`
- Modify: `docs/superpowers/plans/2026-12-06-issue-92-notifications-service.md` (checkboxes)

**Interfaces:**
- Consumes: tudo acima.
- Produces: branch pronta para PR, com evidência de testes/lint.

- [ ] **Step 1: Instalar e travar dependências**

```bash
poetry -C linx_core/services/notifications_api install
poetry -C linx_core/services/control_api install
```

Expected: `poetry.lock` gerado/atualizado nos pacotes alterados.

- [ ] **Step 2: Rodar testes e lint do serviço novo**

```bash
poetry -C linx_core/services/notifications_api run pytest --cov=src --cov-report=term-missing --cov-fail-under=70
poetry -C linx_core/services/notifications_api run black --check src tests
poetry -C linx_core/services/notifications_api run isort --check-only src tests
poetry -C linx_core/services/notifications_api run flake8 src tests
poetry -C linx_core/services/notifications_api run mypy src tests
```

Expected: todos PASS, cobertura >= 70%.

- [ ] **Step 3: Rodar testes e lint do control_api**

Requer Postgres de teste em `localhost:55432` (`DATABASE_URL=postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx`).

```bash
poetry -C linx_core/services/control_api run pytest --cov=src --cov-report=term-missing --cov-fail-under=70
poetry -C linx_core/services/control_api run black --check src tests
poetry -C linx_core/services/control_api run isort --check-only src tests
poetry -C linx_core/services/control_api run flake8 src tests
poetry -C linx_core/services/control_api run mypy src tests
```

Expected: todos PASS, cobertura >= 70%.

- [ ] **Step 4: Atualizar README com teste manual**

Documentar:
- copiar `.env.example` para `.env` e preencher `TELEGRAM_BOT_TOKEN`, chat/destinos e SMTP;
- `docker compose up -d db notifications_api control_api`;
- envio simulado via `curl` autenticado no endpoint;
- teste real: criar regra `telegram`/`email`, disparar `ReportViolation` e conferir `Alert.notified=true`.

- [ ] **Step 5: Revisar `git status` e diff**

Run: `git status --short && git diff --stat`
Expected: só arquivos da issue #92; `.env` local ausente do stage.

- [ ] **Step 6: Commit final**

```bash
git add linx_core/README.md docs/superpowers/plans/2026-12-06-issue-92-notifications-service.md
git commit -m "docs(notifications): documenta operação e conclusão da issue (#92)"
```

---

### Task 10: Push, PR e loop de review

**Files:**
- None (GitHub).

**Interfaces:**
- Consumes: branch validada.
- Produces: PR contra `develop`, code review externo e correções.

- [ ] **Step 1: Push da branch**

```bash
git push -u origin feat/92-notifications-service
```

- [ ] **Step 2: Abrir PR contra `develop`**

Título: `feat(notifications): serviço de notificações Telegram + SMTP (#92)`.
Corpo: o que foi feito, arquivos, como testar, o que o CI cobre, pendências (retry durável, duplicidade em timeout).

- [ ] **Step 3: Disparar review subagente `glm5.4 low`**

Instruir o subagente a revisar o diff da PR contra `origin/develop`, apontar bugs, riscos de segurança, testes faltantes e inconsistências com a spec.

- [ ] **Step 4: Corrigir achados e repetir review**

Para cada rodada: aplicar correções, rodar testes/lint, commitar com `fix(notifications): ... (#92)`, push, pedir novo review. Repetir até o reviewer não encontrar erro relevante.

- [ ] **Step 5: Merge**

Após review limpo e CI verde, fazer merge da PR na `develop` conforme autorização do usuário.
