"""Constantes e derivações da topologia canônica de uplinks (#376).

Módulo puro: não importa ``pika`` nem abre conexão.
"""

from __future__ import annotations

CANONICAL_EXCHANGE_TYPE = "topic"
CANONICAL_QUEUE_PREFIX = "linx.telemetry"


def _clean_app_id(app_id: str) -> str:
    cleaned = (app_id or "").strip()
    if not cleaned:
        raise ValueError("app_id não pode ser vazio")
    return cleaned


def canonical_routing_key(app_id: str) -> str:
    """Routing key única de uma aplicação: ``tenant.{app_id}.canonical``."""
    return f"tenant.{_clean_app_id(app_id)}.canonical"


def canonical_queue(app_id: str) -> str:
    """Fila canônica por aplicação: ``linx.telemetry.{app_id}.canonical``."""
    return f"{CANONICAL_QUEUE_PREFIX}.{_clean_app_id(app_id)}.canonical"


def canonical_exchange(app_id: str) -> str:
    """Exchange canônica da aplicação: ``linx.telemetry.{app_id}.events``."""
    return f"{CANONICAL_QUEUE_PREFIX}.{_clean_app_id(app_id)}.events"
