"""Logging estruturado (JSON), correlação e redação de segredos.

Módulo stdlib-only usado pelos serviços do LINX. O formato texto continua
sendo o default para desenvolvimento/testes; ``LOG_FORMAT=json`` ativa o
handler JSON no root e a integração com os loggers do Uvicorn.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol
from uuid import uuid4

_JSON_FORMATS = frozenset({"json", "structured"})
_DEFAULT_LOG_LEVEL = logging.INFO
_REQUEST_ID_HEADER = b"x-request-id"
_MAX_REQUEST_ID_LENGTH = 128
_REQUEST_ID_PATTERN = re.compile(
    rf"^[A-Za-z0-9._:-]{{1,{_MAX_REQUEST_ID_LENGTH}}}$"
)

# ContextVar pública: qualquer código pode ler o id do request/execução atual.
request_id_var: ContextVar[str | None] = ContextVar(
    "linx_request_id", default=None
)

# O lookahead (?!%) preserva placeholders de log (``%s``/``%d``) no
# ``record.msg``; o valor vindo em ``record.args`` é tratado depois.
_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)(?!%)(\S+)"),
        r"\1***",
    ),
    (
        re.compile(r"(?i)(x-service-token\s*[:=]\s*)(?!%)(\S+)"),
        r"\1***",
    ),
    (
        re.compile(
            r"(?i)\b(token|password|passwd|secret|api_key|apikey)"
            r"\s*=\s*(?!%)([^\s&,;]+)"
        ),
        r"\1=***",
    ),
    (
        re.compile(r"(?i)(?<![\w])([?&]?)(ticket\s*=\s*)(?!%)([^\s&,;]+)"),
        r"\1\2***",
    ),
)


def get_request_id() -> str | None:
    """Retorna o request id do contexto atual, se houver."""
    return request_id_var.get()


def set_request_id(value: str | None) -> Token[str | None]:
    """Seta o request id do contexto e retorna o token para reset."""
    return request_id_var.set(value)


def reset_request_id(token: Token[str | None]) -> None:
    """Restaura o request id anterior ao ``set_request_id``."""
    request_id_var.reset(token)


def _redact_text(value: str) -> str:
    redacted = value
    for pattern, replacement in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def _redact_args(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, Mapping):
        return {key: _redact_args(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_redact_args(item) for item in value)
    if isinstance(value, list):
        return [_redact_args(item) for item in value]
    return value


class RedactionFilter(logging.Filter):
    """Mascara credenciais em ``record.msg`` e ``record.args``.

    A mensagem final é conferida com ``getMessage()``: se a combinação de
    mensagem + argumentos formar um ``chave=valor`` sensível (ex.:
    ``logger.info("token=%s", token)``), o resultado renderizado é redigido e
    os argumentos são descartados para não vazar o valor.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _redact_text(record.msg)
        if record.args:
            record.args = _redact_args(record.args)

        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001 - logging trata erros de formato
            return True

        redacted = _redact_text(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()

        return True


class JsonFormatter(logging.Formatter):
    """Serializa um ``LogRecord`` em uma linha JSON estável."""

    def __init__(
        self,
        *,
        service: str,
        environment: str | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.environment = environment or os.getenv(
            "ENVIRONMENT", "development"
        )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "environment": self.environment,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id:
            payload["request_id"] = request_id

        for field in ("trace_id", "event", "duration_ms"):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


class RequestIdMiddleware:
    """Middleware ASGI puro de correlação por ``X-Request-ID``.

    Lê o header do cliente (ou gera UUID4 hex), publica no ContextVar e
    devolve o mesmo id na resposta. WebSocket e lifespan passam direto.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_id = _request_id_from_scope(scope)
        token = set_request_id(request_id)

        async def send_with_request_id(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append(
                    (_REQUEST_ID_HEADER, request_id.encode("latin-1"))
                )
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_request_id(token)


def _request_id_from_scope(scope: Mapping[str, Any]) -> str:
    for name, value in scope.get("headers") or []:
        if name.lower() != _REQUEST_ID_HEADER:
            continue
        candidate = value.decode("latin-1").strip()
        if _REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
        break
    return uuid4().hex


class _MiddlewareApp(Protocol):
    def add_middleware(
        self, middleware_class: Any, *args: Any, **kwargs: Any
    ) -> None: ...


def install_request_id_middleware(app: _MiddlewareApp) -> None:
    """Adiciona o ``RequestIdMiddleware`` a uma app FastAPI/Starlette."""
    app.add_middleware(RequestIdMiddleware)


def _resolve_log_level() -> int:
    raw_level = os.getenv("LOG_LEVEL", "").strip().upper()
    if not raw_level:
        return _DEFAULT_LOG_LEVEL
    level = getattr(logging, raw_level, None)
    return level if isinstance(level, int) else _DEFAULT_LOG_LEVEL


def configure_logging(service: str, *, fallback_to_text: bool = False) -> None:
    """Configura logs JSON quando ``LOG_FORMAT=json|structured``.

    Fora do modo JSON a função é no-op por default, preservando ``caplog`` e
    a configuração de testes. Entrypoints de processo passam
    ``fallback_to_text=True`` para manter o formato texto em desenvolvimento/
    Compose, onde ``LOG_FORMAT`` não é definido. É idempotente: chamadas
    repetidas não duplicam handlers JSON.
    """
    log_format = os.getenv("LOG_FORMAT", "").strip().lower()
    if log_format not in _JSON_FORMATS:
        if fallback_to_text:
            logging.basicConfig(
                level=_resolve_log_level(),
                format="%(asctime)s %(levelname)s %(name)s %(message)s",
            )
        return

    root = logging.getLogger()
    handler = next(
        (
            item
            for item in root.handlers
            if getattr(item, "_linx_json_handler", False)
        ),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler(sys.stdout)
        handler._linx_json_handler = True  # type: ignore[attr-defined]
        handler.setFormatter(JsonFormatter(service=service))
        handler.addFilter(RedactionFilter())
        root.addHandler(handler)
    elif isinstance(handler.formatter, JsonFormatter):
        # Mantém a idempotência sem congelar o service da primeira chamada.
        handler.formatter.service = service

    root.setLevel(_resolve_log_level())

    # Uvicorn instala handlers próprios (propagate=False) no startup. Ao
    # remover e propagar, os logs da aplicação e do servidor saem no mesmo
    # JSON do root.
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(logger_name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(logging.NOTSET)
