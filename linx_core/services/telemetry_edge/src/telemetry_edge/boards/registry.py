"""Registry de adaptadores de board por ``kind``."""

from __future__ import annotations

from telemetry_edge.boards.base import BoardAdapter
from telemetry_edge.boards.thingsboard import ThingsBoardAdapter

_ADAPTERS: dict[str, BoardAdapter] = {
    "thingsboard": ThingsBoardAdapter(),
}


def adapter_for(kind: str) -> BoardAdapter:
    """Retorna o adaptador padrão do board; ``ValueError`` se desconhecido."""
    try:
        return _ADAPTERS[kind]
    except KeyError as exc:
        raise ValueError(f"board adapter desconhecido: {kind!r}") from exc


def all_adapters(*, timeout: float = 10.0) -> dict[str, BoardAdapter]:
    """Instâncias configuradas, para o lifespan do telemetry-edge."""
    return {
        "thingsboard": ThingsBoardAdapter(timeout=timeout),
    }
