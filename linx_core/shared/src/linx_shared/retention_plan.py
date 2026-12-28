"""Contrato de políticas de retenção por plano de tenant (#449).

O plano vive opcionalmente em ``Tenant.tags["plan"]``. A whitelist é fechada:
ausente ou desconhecido cai no fallback conservador (default). O mesmo
contrato é usado pelo control_api (origem), provisionamento/edge (env/sync) e
pelo script de migração.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

PLAN_TAG = "plan"


@dataclass(frozen=True)
class RetentionPolicy:
    """Janelas em dias para telemetria (Timescale) e webhooks."""

    telemetry_retention_days: int
    telemetry_compression_days: int
    webhook_delivery_retention_days: int


# Whitelist fechada. Valores conservadores; mudar exige atualizar o contrato.
PLAN_POLICIES: dict[str, RetentionPolicy] = {
    "free": RetentionPolicy(
        telemetry_retention_days=30,
        telemetry_compression_days=7,
        webhook_delivery_retention_days=7,
    ),
    "standard": RetentionPolicy(
        telemetry_retention_days=90,
        telemetry_compression_days=14,
        webhook_delivery_retention_days=30,
    ),
    "pro": RetentionPolicy(
        telemetry_retention_days=365,
        telemetry_compression_days=30,
        webhook_delivery_retention_days=90,
    ),
}

DEFAULT_PLAN_POLICY = PLAN_POLICIES["free"]


def normalize_plan(value: Any) -> str | None:
    """Normaliza um slug de plano; fora da whitelist devolve ``None``."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned in PLAN_POLICIES:
        return cleaned
    return None


def resolve_tags_plan(tags: Mapping[str, Any] | None) -> str | None:
    """Extrai e valida ``tags["plan"]``; ausente/desconhecido -> ``None``."""
    if not isinstance(tags, Mapping):
        return None
    return normalize_plan(tags.get(PLAN_TAG))


def policy_for_plan(
    plan: str | None,
    *,
    fallback: RetentionPolicy = DEFAULT_PLAN_POLICY,
) -> RetentionPolicy:
    """Resolve a política; usa ``fallback`` se ausente/desconhecido."""
    normalized = normalize_plan(plan)
    if normalized is None:
        return fallback
    return PLAN_POLICIES[normalized]
