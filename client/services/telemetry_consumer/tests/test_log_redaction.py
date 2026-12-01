"""O ticket do WebSocket nunca deve aparecer nos logs."""

import logging

from telemetry_consumer.log_redaction import (
    REDACTED,
    TicketRedactionFilter,
    install_ticket_redaction,
)


def _ws_record(*args: object) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        1,
        '%s - "WebSocket %s" [accepted]',
        args,
        None,
    )


def test_filter_redacts_ticket_in_log_args():
    record = _ws_record(
        "127.0.0.1",
        "/ws/telemetry/app-1?ticket=segredo.jwt&x=1",
    )

    assert TicketRedactionFilter().filter(record) is True
    message = record.getMessage()
    assert "segredo.jwt" not in message
    assert f"ticket={REDACTED}" in message


def test_filter_redacts_ticket_in_message_string():
    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        1,
        "GET /ws/telemetry/app-1?ticket=segredo.jwt",
        (),
        None,
    )

    TicketRedactionFilter().filter(record)

    assert "segredo.jwt" not in record.getMessage()


def test_install_is_idempotent_on_uvicorn_loggers():
    install_ticket_redaction()
    install_ticket_redaction()

    for name in ("uvicorn.error", "uvicorn.access"):
        filters = logging.getLogger(name).filters
        assert (
            sum(isinstance(item, TicketRedactionFilter) for item in filters)
            == 1
        )
