"""Regras de domínio da frota de gateways compartilhados (#459).

Heurística de estado a partir do ``last_seen_at`` do ChirpStack:
- sem ``last_seen_at`` -> ``never_seen``;
- idade <= 15 min -> ``online``;
- 15 min < idade <= 60 min -> ``degraded``;
- idade > 60 min -> ``offline``.

A associação de dispositivos/clientes a cada gateway fica fora deste módulo
(deferida); a visão de capacidade considera apenas os limites declarados no
inventário local.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Literal

GatewayStatus = Literal["online", "degraded", "offline", "never_seen"]

GATEWAY_ID_RE = re.compile(r"^[0-9a-f]{16}$")
ONLINE_MAX_AGE = timedelta(minutes=15)
OFFLINE_AGE = timedelta(minutes=60)


def validate_gateway_id(value: str) -> str:
    """Valida GatewayID LoRaWAN: exatamente 16 hex minúsculos."""
    if not isinstance(value, str) or GATEWAY_ID_RE.fullmatch(value) is None:
        raise ValueError("gateway_id must be 16 lowercase hexadecimal chars")
    return value


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def classify_gateway_status(
    last_seen_at: datetime | None,
    *,
    now: datetime | None = None,
) -> GatewayStatus:
    if last_seen_at is None:
        return "never_seen"
    current = as_utc(now) if now is not None else datetime.now(timezone.utc)
    age = current - as_utc(last_seen_at)
    if age <= ONLINE_MAX_AGE:
        return "online"
    if age <= OFFLINE_AGE:
        return "degraded"
    return "offline"


def alert_for_status(
    gateway_id: str,
    status: GatewayStatus,
    *,
    last_seen_at: datetime | None,
) -> dict | None:
    if status == "degraded":
        return {
            "gateway_id": gateway_id,
            "alert_type": "gateway_degraded",
            "severity": "warning",
            "status": status,
            "message": (
                "Gateway sem atividade entre 15 e 60 minutos; verificar "
                "conectividade e energia."
            ),
            "last_seen_at": last_seen_at,
        }
    if status == "offline":
        return {
            "gateway_id": gateway_id,
            "alert_type": "gateway_offline",
            "severity": "critical",
            "status": status,
            "message": (
                "Gateway sem atividade há mais de 60 minutos; verificar "
                "imediatamente."
            ),
            "last_seen_at": last_seen_at,
        }
    return None
