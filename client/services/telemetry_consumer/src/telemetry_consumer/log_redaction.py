"""Redação do ticket do WebSocket em logs de acesso/handshake.

O ticket `type=ws` é uma credencial bearer enviada na query string. O uvicorn
registra o caminho completo do handshake em `uvicorn.error`, inclusive quando
`--no-access-log` está ativo. Este filtro substitui o valor do `ticket` antes
de qualquer handler formatar o registro.
"""

import logging
import re

REDACTED = "[REDACTED]"
_TICKET_RE = re.compile(r"(ticket=)[^&\s\"']+")


def redact_ticket(value: str) -> str:
    """Remove o valor de `ticket=` mantendo o restante da URL."""
    return _TICKET_RE.sub(rf"\1{REDACTED}", value)


class TicketRedactionFilter(logging.Filter):
    """Filtro de logging que remove tickets da mensagem e dos argumentos."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_ticket(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_ticket(arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        elif isinstance(record.args, dict):
            record.args = {
                key: redact_ticket(value) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        return True


def install_ticket_redaction() -> None:
    """Anexa o filtro aos loggers do uvicorn de forma idempotente."""
    for name in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(
            isinstance(item, TicketRedactionFilter) for item in logger.filters
        ):
            logger.addFilter(TicketRedactionFilter())
