import asyncio
import io
import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

import pytest

from linx_shared.logging import (
    JsonFormatter,
    RedactionFilter,
    RequestIdMiddleware,
    configure_logging,
    get_request_id,
    reset_request_id,
    set_request_id,
)


@contextmanager
def _capture_log(
    service: str = "test-service",
    environment: str = "test",
) -> Iterator[tuple[logging.Logger, io.StringIO]]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        JsonFormatter(service=service, environment=environment)
    )
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger(f"tests.logging.{uuid4().hex}")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    try:
        yield logger, stream
    finally:
        logger.handlers.clear()


def _last_payload(stream: io.StringIO) -> dict:
    lines = [line for line in stream.getvalue().splitlines() if line]
    assert len(lines) == 1
    return json.loads(lines[0])


def test_json_formatter_includes_required_fields():
    with _capture_log() as (logger, stream):
        logger.info("mensagem de teste")

    payload = _last_payload(stream)
    assert set(payload) == {
        "timestamp",
        "level",
        "service",
        "environment",
        "logger",
        "message",
    }
    assert payload["level"] == "INFO"
    assert payload["service"] == "test-service"
    assert payload["environment"] == "test"
    assert payload["message"] == "mensagem de teste"
    assert payload["logger"].startswith("tests.logging.")
    timestamp = datetime.fromisoformat(payload["timestamp"])
    assert timestamp.utcoffset() is not None
    assert timestamp.utcoffset().total_seconds() == 0


def test_json_formatter_includes_request_id_and_optional_fields():
    token = set_request_id("req-123")
    try:
        with _capture_log() as (logger, stream):
            logger.info(
                "job concluido",
                extra={
                    "trace_id": "trace-abc",
                    "event": "job.done",
                    "duration_ms": 42,
                },
            )
    finally:
        reset_request_id(token)

    payload = _last_payload(stream)
    assert payload["request_id"] == "req-123"
    assert payload["trace_id"] == "trace-abc"
    assert payload["event"] == "job.done"
    assert payload["duration_ms"] == 42


def test_json_formatter_records_exception_traceback():
    with _capture_log() as (logger, stream):
        try:
            raise ValueError("boom")
        except ValueError:
            logger.exception("falha ao processar")

    payload = _last_payload(stream)
    assert payload["level"] == "ERROR"
    assert "ValueError: boom" in payload["exception"]
    assert "Traceback (most recent call last)" in payload["exception"]


@pytest.mark.parametrize(
    ("raw_message", "secret", "expected_fragment"),
    [
        (
            "Authorization: Bearer abc.def.ghi",
            "abc.def.ghi",
            "Authorization: Bearer ***",
        ),
        (
            "X-Service-Token: token-super-secreto",
            "token-super-secreto",
            "X-Service-Token: ***",
        ),
        (
            "x-service-token=token-super-secreto",
            "token-super-secreto",
            "x-service-token=***",
        ),
        ("token=abc123&next=1", "abc123", "next=1"),
        ("password=hunter2", "hunter2", "password=***"),
        ("secret=topsecret", "topsecret", "secret=***"),
        ("api_key=key-123", "key-123", "api_key=***"),
        (
            "https://host/path?ticket=ticket-abc&x=1",
            "ticket-abc",
            "?ticket=***&x=1",
        ),
        ("ticket=ticket-abc", "ticket-abc", "ticket=***"),
    ],
)
def test_redaction_filter_masks_secrets(
    raw_message: str,
    secret: str,
    expected_fragment: str,
):
    record = logging.LogRecord(
        "tests.logging",
        logging.INFO,
        __file__,
        1,
        raw_message,
        None,
        None,
    )

    assert RedactionFilter().filter(record) is True

    rendered = record.getMessage()
    assert secret not in rendered
    assert "***" in rendered
    assert expected_fragment in rendered


def test_redaction_filter_does_not_match_ticket_substring():
    record = logging.LogRecord(
        "tests.logging",
        logging.INFO,
        __file__,
        1,
        "myticket=not-a-credential",
        None,
        None,
    )

    RedactionFilter().filter(record)

    assert record.getMessage() == "myticket=not-a-credential"


def test_redaction_filter_preserves_placeholders_without_secrets():
    record = logging.LogRecord(
        "tests.logging",
        logging.INFO,
        __file__,
        1,
        "user=%s action=%s",
        ("bob", "login"),
        None,
    )

    RedactionFilter().filter(record)

    assert record.msg == "user=%s action=%s"
    assert record.args == ("bob", "login")
    assert record.getMessage() == "user=bob action=login"


def test_redaction_filter_masks_secret_passed_as_argument():
    record = logging.LogRecord(
        "tests.logging",
        logging.INFO,
        __file__,
        1,
        "request token=%s",
        ("abc123",),
        None,
    )

    RedactionFilter().filter(record)

    assert "abc123" not in record.getMessage()
    assert record.getMessage() == "request token=***"


def test_json_log_redacts_secret_from_logged_message():
    with _capture_log() as (logger, stream):
        logger.info("login com password=%s", "hunter2")

    payload = _last_payload(stream)
    assert "hunter2" not in json.dumps(payload)
    assert payload["message"] == "login com password=***"


def _http_scope(headers: list[tuple[bytes, bytes]]) -> dict:
    return {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
    }


def _run_middleware(scope: dict, app) -> list[dict]:
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    middleware = RequestIdMiddleware(app)
    asyncio.run(middleware(scope, receive, send))
    return sent


def test_request_id_middleware_uses_incoming_header():
    seen: dict[str, str | None] = {}

    async def app(scope, receive, send):
        seen["request_id"] = get_request_id()
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    sent = _run_middleware(
        _http_scope([(b"x-request-id", b"client-request-1")]), app
    )

    headers = dict(sent[0]["headers"])
    assert headers[b"x-request-id"] == b"client-request-1"
    assert seen["request_id"] == "client-request-1"
    assert get_request_id() is None


def test_request_id_middleware_generates_uuid4_hex_when_absent():
    seen: dict[str, str | None] = {}

    async def app(scope, receive, send):
        seen["request_id"] = get_request_id()
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    sent = _run_middleware(_http_scope([]), app)

    headers = dict(sent[0]["headers"])
    generated = headers[b"x-request-id"].decode("ascii")
    assert re.fullmatch(r"[0-9a-f]{32}", generated)
    assert seen["request_id"] == generated
    assert get_request_id() is None


def test_request_id_middleware_ignores_invalid_header():
    seen: dict[str, str | None] = {}

    async def app(scope, receive, send):
        seen["request_id"] = get_request_id()
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    sent = _run_middleware(
        _http_scope([(b"x-request-id", b"invalid header value")]), app
    )

    generated = dict(sent[0]["headers"])[b"x-request-id"].decode("ascii")
    assert generated != "invalid header value"
    assert seen["request_id"] == generated


def test_request_id_middleware_passes_websocket_through():
    seen: dict[str, str | None] = {}
    sent: list[dict] = []

    async def app(scope, receive, send):
        seen["request_id"] = get_request_id()
        await send({"type": "websocket.accept"})

    async def receive() -> dict:
        return {"type": "websocket.connect"}

    async def send(message: dict) -> None:
        sent.append(message)

    middleware = RequestIdMiddleware(app)
    asyncio.run(
        middleware(
            {"type": "websocket", "path": "/ws", "headers": []},
            receive,
            send,
        )
    )

    assert seen["request_id"] is None
    assert sent == [{"type": "websocket.accept"}]
    assert get_request_id() is None


def test_request_id_middleware_resets_context_on_exception():
    async def app(scope, receive, send):
        assert get_request_id() == "req-error"
        raise RuntimeError("falha")

    middleware = RequestIdMiddleware(app)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    async def send(message: dict) -> None:
        raise AssertionError("não deveria enviar resposta")

    with pytest.raises(RuntimeError, match="falha"):
        asyncio.run(
            middleware(
                _http_scope([(b"x-request-id", b"req-error")]),
                receive,
                send,
            )
        )

    assert get_request_id() is None


def test_configure_logging_is_noop_outside_json_mode(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level

    try:
        configure_logging("test-service")
        assert list(root.handlers) == original_handlers
        assert root.level == original_level
    finally:
        root.handlers[:] = original_handlers
        root.setLevel(original_level)


def test_configure_logging_fallback_to_text_calls_basic_config(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr(
        logging, "basicConfig", lambda **kwargs: calls.append(kwargs)
    )

    configure_logging("test-service", fallback_to_text=True)

    assert len(calls) == 1
    assert calls[0]["format"] == (
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )


def test_configure_logging_updates_service_on_second_call(monkeypatch):
    monkeypatch.setenv("LOG_FORMAT", "json")
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level

    try:
        configure_logging("first-service")
        configure_logging("second-service")
        installed = [
            handler
            for handler in root.handlers
            if getattr(handler, "_linx_json_handler", False)
        ]
        assert len(installed) == 1
        assert isinstance(installed[0].formatter, JsonFormatter)
        assert installed[0].formatter.service == "second-service"
    finally:
        root.handlers[:] = original_handlers
        root.setLevel(original_level)


def test_configure_logging_json_is_idempotent_and_configures_uvicorn(
    monkeypatch,
):
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    uvicorn_names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    uvicorn_snapshot = {
        name: (
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).propagate,
            logging.getLogger(name).level,
        )
        for name in uvicorn_names
    }

    try:
        configure_logging("test-service")
        configure_logging("test-service")

        installed = [
            handler
            for handler in root.handlers
            if getattr(handler, "_linx_json_handler", False)
        ]
        assert len(installed) == 1
        assert isinstance(installed[0].formatter, JsonFormatter)
        assert root.level == logging.DEBUG
        for name in uvicorn_names:
            uvicorn_logger = logging.getLogger(name)
            assert uvicorn_logger.handlers == []
            assert uvicorn_logger.propagate is True
    finally:
        root.handlers[:] = original_handlers
        root.setLevel(original_level)
        for name, (handlers, propagate, level) in uvicorn_snapshot.items():
            uvicorn_logger = logging.getLogger(name)
            uvicorn_logger.handlers[:] = handlers
            uvicorn_logger.propagate = propagate
            uvicorn_logger.setLevel(level)
