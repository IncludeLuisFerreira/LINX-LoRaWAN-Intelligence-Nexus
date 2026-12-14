"""Contrato de adaptadores de boards IoT."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from telemetry_edge.boards.contract import OutboundTelemetry

BoardOutcome = Literal["success", "retry", "dead"]


@dataclass(frozen=True)
class BoardIntegrationRuntime:
    """Integração pronta para uso: config + credenciais já decifradas."""

    id: uuid.UUID
    application_id: uuid.UUID
    kind: str
    config: dict[str, Any]
    credentials: dict[str, Any]
    enabled: bool = True


@dataclass(frozen=True)
class BoardSendResult:
    """Resultado de uma tentativa de envio de um lote."""

    outcome: BoardOutcome
    status_code: int | None = None
    error: str | None = None


class BoardAdapter(Protocol):
    """Publica telemetria em um board externo."""

    kind: str

    async def send(
        self,
        integration: BoardIntegrationRuntime,
        items: list[OutboundTelemetry],
    ) -> BoardSendResult:
        """Envia um lote de um único device; nunca levanta exceção."""

    async def close(self) -> None:
        """Libera recursos de rede."""
