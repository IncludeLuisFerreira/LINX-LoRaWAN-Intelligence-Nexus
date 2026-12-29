"""Catálogo único de modalidade, plano, limites e features (#458).

Fonte de verdade compartilhada entre ``control_api`` (onboarding, quotas e
feature gating), provisionamento e documentação. Regras:

- modalidade whitelist: ``saas`` | ``infra`` (fallback ``saas``);
- plano whitelist: ``free`` | ``standard`` | ``pro`` (fallback ``free``);
- limites numéricos por plano seguem a semântica de quota de #444:
  ``0`` explícito bloqueia com ``403 feature_disabled``; ausência de linha
  mantém o legado/ilimitado. O onboarding semeia apenas limites positivos
  do plano em ``tenant_quota``, sem sobrescrever overrides existentes;
- features SaaS desabilitadas em ``infra`` respondem ``403 feature_disabled``
  no backend, sem semear ``0`` em todos os recursos de quota.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from linx_shared.models.tenant_quota import (
    QUOTA_APPLICATIONS,
    QUOTA_CONTAINERS,
    QUOTA_DEVICES,
    QUOTA_DOWNLINKS_PER_DAY,
    QUOTA_GATEWAYS,
    QUOTA_STORAGE_BYTES,
    QUOTA_UPLINKS_PER_DAY,
)

MODALITY_SAAS = "saas"
MODALITY_INFRA = "infra"
MODALITIES: tuple[str, ...] = (MODALITY_SAAS, MODALITY_INFRA)
DEFAULT_MODALITY = MODALITY_SAAS

PLAN_FREE = "free"
PLAN_STANDARD = "standard"
PLAN_PRO = "pro"
PLANS: tuple[str, ...] = (PLAN_FREE, PLAN_STANDARD, PLAN_PRO)
DEFAULT_PLAN = PLAN_FREE

GIB = 1024**3
TIB = 1024**4

FEATURE_DASHBOARD = "dashboard"
FEATURE_RULES = "rules"
FEATURE_ALERTS = "alerts"
FEATURE_NOTIFICATION_CONTACTS = "notification_contacts"
FEATURE_BOARD_INTEGRATIONS = "board_integrations"
FEATURE_API = "api"
FEATURE_WEBHOOKS = "webhooks"
FEATURE_SSE = "sse"
FEATURE_TELEMETRY_READ = "telemetry_read"
FEATURE_SOUTHBOUND_INGEST = "southbound_ingest"
FEATURE_DEVICES = "devices"
FEATURE_DOWNLINKS = "downlinks"

ALL_FEATURES: frozenset[str] = frozenset(
    {
        FEATURE_DASHBOARD,
        FEATURE_RULES,
        FEATURE_ALERTS,
        FEATURE_NOTIFICATION_CONTACTS,
        FEATURE_BOARD_INTEGRATIONS,
        FEATURE_API,
        FEATURE_WEBHOOKS,
        FEATURE_SSE,
        FEATURE_TELEMETRY_READ,
        FEATURE_SOUTHBOUND_INGEST,
        FEATURE_DEVICES,
        FEATURE_DOWNLINKS,
    }
)

SAAS_ONLY_FEATURES: frozenset[str] = frozenset(
    {
        FEATURE_DASHBOARD,
        FEATURE_RULES,
        FEATURE_ALERTS,
        FEATURE_NOTIFICATION_CONTACTS,
        FEATURE_BOARD_INTEGRATIONS,
    }
)

MODALITY_FEATURES: dict[str, frozenset[str]] = {
    MODALITY_SAAS: ALL_FEATURES,
    MODALITY_INFRA: ALL_FEATURES - SAAS_ONLY_FEATURES,
}


@dataclass(frozen=True)
class PlanLimits:
    applications: int
    devices: int
    gateways: int
    containers: int
    downlinks_per_day: int
    uplinks_per_day: int
    storage_bytes: int

    def as_quota_rows(self) -> dict[str, int]:
        return {
            QUOTA_APPLICATIONS: self.applications,
            QUOTA_DEVICES: self.devices,
            QUOTA_GATEWAYS: self.gateways,
            QUOTA_CONTAINERS: self.containers,
            QUOTA_DOWNLINKS_PER_DAY: self.downlinks_per_day,
            QUOTA_UPLINKS_PER_DAY: self.uplinks_per_day,
            QUOTA_STORAGE_BYTES: self.storage_bytes,
        }


PLAN_LIMITS: dict[str, PlanLimits] = {
    PLAN_FREE: PlanLimits(
        applications=1,
        devices=50,
        gateways=0,
        containers=1,
        downlinks_per_day=1_000,
        uplinks_per_day=10_000,
        storage_bytes=1 * GIB,
    ),
    PLAN_STANDARD: PlanLimits(
        applications=5,
        devices=1_000,
        gateways=5,
        containers=5,
        downlinks_per_day=50_000,
        uplinks_per_day=1_000_000,
        storage_bytes=50 * GIB,
    ),
    PLAN_PRO: PlanLimits(
        applications=25,
        devices=25_000,
        gateways=50,
        containers=25,
        downlinks_per_day=1_000_000,
        uplinks_per_day=50_000_000,
        storage_bytes=1 * TIB,
    ),
}


def normalize_modality(
    value: Any, *, fallback: str | None = DEFAULT_MODALITY
) -> str | None:
    """Normaliza modalidade; fora da whitelist devolve ``fallback``."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in MODALITY_FEATURES:
            return cleaned
    return fallback


def normalize_plan(
    value: Any, *, fallback: str | None = DEFAULT_PLAN
) -> str | None:
    """Normaliza plano; fora da whitelist devolve ``fallback``."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in PLAN_LIMITS:
            return cleaned
    return fallback


def resolve_modality(tenant: Any) -> str:
    value = getattr(tenant, "modality", None)
    if value is None and isinstance(tenant, dict):
        value = tenant.get("modality")
    return normalize_modality(value) or DEFAULT_MODALITY


def resolve_plan(tenant: Any, tags: dict[str, Any] | None = None) -> str:
    value = getattr(tenant, "plan", None)
    if value is None and isinstance(tenant, dict):
        value = tenant.get("plan")
    resolved = normalize_plan(value, fallback=None)
    if resolved is not None:
        return resolved
    if tags is None:
        tags = (
            getattr(tenant, "tags", None)
            if not isinstance(tenant, dict)
            else tenant.get("tags")
        )
    if isinstance(tags, dict):
        tag_plan = normalize_plan(tags.get("plan"), fallback=None)
        if tag_plan is not None:
            return tag_plan
    return DEFAULT_PLAN


def plan_limits(plan: str | None) -> PlanLimits:
    resolved = normalize_plan(plan) or DEFAULT_PLAN
    return PLAN_LIMITS[resolved]


def quota_seed_for_plan(plan: str | None) -> dict[str, int]:
    """Limites positivos do plano para semear em ``tenant_quota``.

    Valores ``0`` são omitidos de propósito: features indisponíveis são
    bloqueadas explicitamente por modalidade/feature gate, não por um
    conjunto de linhas zero em todos os recursos.
    """
    return {
        resource: limit
        for resource, limit in plan_limits(plan).as_quota_rows().items()
        if limit > 0
    }


def feature_enabled(modality: Any, feature: str) -> bool:
    resolved = normalize_modality(modality) or DEFAULT_MODALITY
    return feature in MODALITY_FEATURES[resolved]


def enabled_features(modality: Any) -> frozenset[str]:
    resolved = normalize_modality(modality) or DEFAULT_MODALITY
    return MODALITY_FEATURES[resolved]
