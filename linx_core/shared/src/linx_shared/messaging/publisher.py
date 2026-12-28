"""Façade de publicação do evento canônico (#376).

A entrega confiável (``delivery_mode=2`` + publisher confirms) fica no
``PikaPublisher``; aqui só se resolve exchange/routing key e se garante que
apenas o ``CanonicalUplinkEvent`` é serializado.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from linx_shared.messaging.events import (
    canonical_exchange,
    canonical_routing_key,
)
from linx_shared.messaging.ports import Publisher
from linx_shared.schemas.canonical_event import CanonicalUplinkEvent


class CanonicalEventPublisher:
    """Publica ``CanonicalUplinkEvent`` na exchange canônica do tenant."""

    def __init__(
        self,
        publisher: Publisher,
        *,
        topology_declarer: Callable[[str], None] | None = None,
    ) -> None:
        self._publisher = publisher
        if topology_declarer is None:
            candidate = getattr(publisher, "declare_canonical_topology", None)
            if callable(candidate):
                topology_declarer = candidate
        self._topology_declarer = topology_declarer

    def publish(self, event: CanonicalUplinkEvent) -> None:
        # Garante exchange/fila/binding idempotentes antes de publicar, para
        # que um broker limpo não devolva 404/UnroutableError.
        if self._topology_declarer is not None:
            self._topology_declarer(str(event.app_id))
        payload = json.loads(event.model_dump_json())
        self._publisher.publish(
            canonical_exchange(str(event.app_id)),
            canonical_routing_key(str(event.app_id)),
            payload,
            message_id=str(event.event_id),
        )

    def close(self) -> None:
        self._publisher.close()
