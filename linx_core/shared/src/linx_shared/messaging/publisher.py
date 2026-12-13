"""Façade de publicação do evento canônico (#376).

A entrega confiável (``delivery_mode=2`` + publisher confirms) fica no
``PikaPublisher``; aqui só se resolve exchange/routing key e se garante que
apenas o ``CanonicalUplinkEvent`` é serializado.
"""

from __future__ import annotations

import json

from linx_shared.messaging.events import (
    CANONICAL_EXCHANGE,
    canonical_routing_key,
)
from linx_shared.messaging.ports import Publisher
from linx_shared.schemas.canonical_event import CanonicalUplinkEvent


class CanonicalEventPublisher:
    """Publica ``CanonicalUplinkEvent`` em ``tenant.{app_id}.canonical``."""

    def __init__(self, publisher: Publisher) -> None:
        self._publisher = publisher

    def publish(self, event: CanonicalUplinkEvent) -> None:
        payload = json.loads(event.model_dump_json())
        self._publisher.publish(
            CANONICAL_EXCHANGE,
            canonical_routing_key(str(event.app_id)),
            payload,
            message_id=str(event.event_id),
        )

    def close(self) -> None:
        self._publisher.close()
