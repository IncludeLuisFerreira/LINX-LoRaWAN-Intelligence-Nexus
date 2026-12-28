"""Serviço de auditoria de mutações do plano de controlo (#450).

- Escrita best-effort em sessão própria, depois do sucesso da mutação.
- Falha de auditoria é logada como crítica e nunca reverte a mutação.
- ``delta`` passa por whitelist opcional + denylist recursiva de segredos.
- Ator canónico: ``user|service|edge|system`` com ``actor_id`` estável.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable
from uuid import UUID

from linx_shared.auth_revocation import record_auth_metric
from linx_shared.db.base import SessionLocal
from linx_shared.logging import get_request_id
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import AuditLog

logger = logging.getLogger(__name__)

ACTOR_TYPES = frozenset({"user", "service", "edge", "system"})

# Denylist recursiva, case-insensitive. Inclui explicitamente segredos e
# headers sensíveis; "key" cobre app_key, key_hash, key_prefix e afins.
DENY_KEY_PARTS = (
    "secret",
    "token",
    "password",
    "key",
    "authorization",
    "cookie",
    "credential",
    "passphrase",
    "bearer",
)

# Compatível com monkeypatch em testes; produção usa o pool do control_api.
_session_factory: Callable[[], Session] = SessionLocal


@dataclass(frozen=True)
class Actor:
    type: str
    id: str


def _normalize_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).strip().lower())


def is_sensitive_key(key: Any) -> bool:
    normalized = _normalize_key(key)
    return any(part in normalized for part in DENY_KEY_PARTS)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {
            str(k): _jsonable(v)
            for k, v in value.items()
            if not is_sensitive_key(k)
        }
    if isinstance(value, (list, tuple, set)):
        items = [_jsonable(v) for v in value]
        return [item for item in items if item is not None]
    return str(value)


def sanitize_delta(
    delta: dict[str, Any] | None,
    *,
    allowed_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Remove chaves sensíveis recursivamente e aplica whitelist opcional.

    A whitelist só se aplica ao nível de topo; valores aninhados continuam
    sujeitos à denylist recursiva. Strings têm whitespace nas pontas aparado.
    """
    if not delta:
        return {}
    allowed = (
        {str(field).strip() for field in allowed_fields}
        if allowed_fields is not None
        else None
    )
    result: dict[str, Any] = {}
    for raw_key, raw_value in delta.items():
        key = str(raw_key).strip()
        if not key or is_sensitive_key(key):
            continue
        if allowed is not None and key not in allowed:
            continue
        value = _sanitize_value(raw_value)
        if value is not None:
            result[key] = value
    return result


def _sanitize_value(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_key, raw_item in value.items():
            key = str(raw_key).strip()
            if not key or is_sensitive_key(key):
                continue
            item = _sanitize_value(raw_item)
            if item is not None:
                cleaned[key] = item
        return cleaned or None
    if isinstance(value, (list, tuple, set)):
        return [
            item for raw in value if (item := _sanitize_value(raw)) is not None
        ]
    return str(value).strip()


def actor_from_principal(principal: dict[str, Any] | None) -> Actor:
    """JWT de usuário -> user/sub; token de serviço sem JWT -> service."""
    if principal is None:
        return Actor("service", "service-token")
    sub = str(principal.get("sub") or "").strip()
    if not sub:
        return Actor("service", "service-token")
    return Actor("user", sub)


def actor_from_credential(credential: Any) -> Actor:
    """API credential -> service com id da credencial."""
    credential_id = getattr(credential, "id", None)
    return Actor(
        "service",
        str(credential_id) if credential_id is not None else "api-credential",
    )


def actor_from_edge(
    credential: Any | None = None,
    *,
    app_id: UUID | str | None = None,
    dev_eui: str | None = None,
    gateway: str | None = None,
) -> Actor:
    """Chamadas edge -> edge com dev_eui/gateway/app_id como actor_id."""
    actor_id = dev_eui or gateway or app_id
    if actor_id is None and credential is not None:
        actor_id = getattr(credential, "application_id", None)
    if actor_id is None and credential is not None:
        actor_id = getattr(credential, "id", None)
    return Actor("edge", str(actor_id) if actor_id else "edge")


def system_actor(actor_id: str) -> Actor:
    return Actor("system", actor_id)


def record_audit(
    *,
    tenant_id: UUID | str | None,
    actor: Actor | tuple[str, str],
    action: str,
    resource_type: str,
    resource_id: UUID | str | int | None = None,
    delta: dict[str, Any] | None = None,
    allowed_delta_fields: Iterable[str] | None = None,
    request_id: str | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> None:
    """Persiste evento de auditoria em sessão própria (best-effort)."""
    if isinstance(actor, Actor):
        actor_type, actor_id = actor.type, actor.id
    else:
        actor_type, actor_id = actor
    if actor_type not in ACTOR_TYPES:
        record_auth_metric(
            "audit.invalid_actor", action=action, actor_type=actor_type
        )
        logger.critical(
            "audit.invalid_actor event=%s actor_type=%s",
            action,
            actor_type,
            extra={"event": "audit.invalid_actor"},
        )
        return

    cleaned_delta = sanitize_delta(delta, allowed_fields=allowed_delta_fields)
    resolved_request_id = request_id or get_request_id()
    factory = session_factory or _session_factory
    session: Session | None = None
    try:
        session = factory()
        session.add(
            AuditLog(
                tenant_id=UUID(str(tenant_id)) if tenant_id else None,
                actor_type=actor_type,
                actor_id=str(actor_id)[:255],
                action=str(action)[:64],
                resource_type=str(resource_type)[:64],
                resource_id=(
                    None if resource_id is None else str(resource_id)[:255]
                ),
                request_id=(
                    None
                    if resolved_request_id is None
                    else str(resolved_request_id)[:128]
                ),
                delta=cleaned_delta,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.commit()
    except Exception:  # noqa: BLE001 - auditoria nunca derruba a mutação
        if session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
        record_auth_metric(
            "audit.write_failed",
            action=action,
            resource_type=resource_type,
        )
        logger.critical(
            "audit.write_failed action=%s resource_type=%s tenant_id=%s",
            action,
            resource_type,
            tenant_id,
            exc_info=True,
            extra={"event": "audit.write_failed"},
        )
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def purge_expired_audit_logs(
    *,
    retention_days: int | None = None,
    batch_size: int = 1000,
    session_factory: Callable[[], Session] | None = None,
    now: datetime | None = None,
) -> int:
    """Remove eventos mais antigos que a retenção em lotes com lock.

    Cada lote roda em transação própria com ``pg_advisory_xact_lock`` para
    impedir execuções concorrentes de purge; o lock é liberado no commit do
    lote. Devolve o total de linhas removidas.
    """
    days = (
        settings.audit_log_retention_days
        if retention_days is None
        else retention_days
    )
    if days <= 0:
        raise ValueError("retention_days must be greater than zero")
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero")
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    factory = session_factory or _session_factory
    removed = 0

    while True:
        session: Session | None = None
        try:
            session = factory()
            session.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtextextended('audit_log_purge', 0))"
                )
            )
            stale_ids = list(
                session.scalars(
                    select(AuditLog.id)
                    .where(AuditLog.created_at < cutoff)
                    .order_by(AuditLog.created_at, AuditLog.id)
                    .limit(batch_size)
                ).all()
            )
            if not stale_ids:
                session.commit()
                break
            session.execute(delete(AuditLog).where(AuditLog.id.in_(stale_ids)))
            session.commit()
            removed += len(stale_ids)
            if len(stale_ids) < batch_size:
                break
        except Exception:
            if session is not None:
                session.rollback()
            raise
        finally:
            if session is not None:
                session.close()
    return removed


def export_record_json(record: AuditLog) -> str:
    payload = {
        "id": record.id,
        "tenant_id": str(record.tenant_id) if record.tenant_id else None,
        "actor_type": record.actor_type,
        "actor_id": record.actor_id,
        "action": record.action,
        "resource_type": record.resource_type,
        "resource_id": record.resource_id,
        "request_id": record.request_id,
        "delta": record.delta or {},
        "created_at": (
            record.created_at.astimezone(timezone.utc).isoformat()
            if record.created_at
            else None
        ),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
