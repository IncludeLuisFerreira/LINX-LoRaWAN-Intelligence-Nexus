"""Validação/versionamento de tokens no control_api via Redis (#446).

O ``control_api`` não lê tabelas do ``identity_api`` (ADR 0002). A versão
global do usuário e a versão do vínculo tenant vêm do Redis compartilhado,
escritas no bump pelo identity/control. Falha de Redis é fail-closed (503)
por padrão; ``EXT_AUTH_REVOCATION_FAIL_OPEN=true`` permite degradação
explícita e auditada.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException, status
from linx_shared.auth_revocation import (
    bump_version,
    claim_tenant_version,
    claim_version,
    read_version,
    record_auth_metric,
    restore_version_if_unchanged,
    sid_revoked_key,
    snapshot_version_raw,
    tenant_version_key,
    user_version_key,
)
from redis.exceptions import RedisError

from control_api import redis_client
from control_api.config import settings

logger = logging.getLogger(__name__)

AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str = "Could not validate credentials"):
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=AUTH_HEADERS,
    )


def _redis_error(exc: RedisError, *, reason: str, fail_open: bool) -> bool:
    if fail_open:
        record_auth_metric(
            "auth.revocation_fail_open", service="control_api", reason=reason
        )
        logger.warning(
            "auth.revocation_fail_open service=control_api reason=%s "
            "error=%s",
            reason,
            type(exc).__name__,
        )
        return True
    record_auth_metric(
        "auth.revocation_unavailable", service="control_api", reason=reason
    )
    logger.error(
        "auth.revocation_unavailable service=control_api reason=%s "
        "error=%s",
        reason,
        type(exc).__name__,
    )
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="auth.revocation_unavailable",
    ) from exc


def _require_client(redis: Any) -> Any:
    if (
        redis is None
        or not callable(getattr(redis, "get", None))
        or not callable(getattr(redis, "exists", None))
    ):
        record_auth_metric(
            "auth.revocation_unavailable",
            service="control_api",
            reason="redis_client_invalid",
        )
        logger.error(
            "auth.revocation_unavailable service=control_api "
            "reason=redis_client_invalid"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.revocation_unavailable",
        )
    return redis


def _require_version_client(redis: Any) -> Any:
    if redis is None or not callable(getattr(redis, "get", None)):
        record_auth_metric(
            "auth.revocation_unavailable",
            service="control_api",
            reason="redis_client_invalid",
        )
        logger.error(
            "auth.revocation_unavailable service=control_api "
            "reason=redis_client_invalid"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.revocation_unavailable",
        )
    return redis


def validate_access_claims(
    claims: dict[str, Any],
    redis: Any | None = None,
) -> None:
    """Valida denylist de sid e versão global do usuário (fail-closed)."""
    client = _require_client(redis)
    try:
        raw_sid = claims.get("sid")
        if isinstance(raw_sid, str) and raw_sid:
            if client.exists(sid_revoked_key(raw_sid)):
                record_auth_metric("auth.sid_rejected", service="control_api")
                raise _unauthorized()
        subject = str(claims.get("sub", ""))
        expected = read_version(client, user_version_key(subject))
        if claim_version(claims) != expected:
            record_auth_metric(
                "auth.token_version_rejected", service="control_api"
            )
            raise _unauthorized("Token revoked, refresh required")
    except RedisError as exc:
        if _redis_error(
            exc,
            reason="access_check",
            fail_open=settings.ext_auth_revocation_fail_open,
        ):
            return


def validate_tenant_version(
    claims: dict[str, Any],
    tenant_id: Any,
    redis: Any | None = None,
) -> None:
    """Rejeita token cuja claim ``tenant_ver`` ficou atrás da versão atual."""
    if redis is None:
        redis = redis_client.get_auth_redis()
    client = _require_client(redis)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise _unauthorized()
    key = tenant_version_key(subject, tenant_id)
    try:
        expected = read_version(client, key)
    except RedisError as exc:
        _redis_error(
            exc,
            reason="tenant_version_check",
            fail_open=settings.ext_auth_revocation_fail_open,
        )
        return
    if claim_tenant_version(claims, tenant_id) != expected:
        record_auth_metric(
            "auth.tenant_version_rejected", service="control_api"
        )
        raise _unauthorized("Token revoked, refresh required")


def tenant_version(
    redis: Any,
    subject: Any,
    tenant_id: Any,
) -> int:
    """Lê a versão atual do vínculo; erro de Redis é 503."""
    client = _require_version_client(redis)
    try:
        return read_version(
            client, tenant_version_key(str(subject), tenant_id)
        )
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.version_unavailable",
        ) from exc


def tenant_version_snapshot(
    redis: Any,
    subject: Any,
    tenant_id: Any,
) -> Any:
    """Snapshot bruto para compensação de rollback do vínculo."""
    client = _require_version_client(redis)
    try:
        return snapshot_version_raw(
            client, tenant_version_key(str(subject), tenant_id)
        )
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.version_unavailable",
        ) from exc


def bump_tenant_version(
    redis: Any,
    subject: Any,
    tenant_id: Any,
) -> int:
    """Incrementa a versão do vínculo (sub, tenant); falha é 503."""
    client = _require_version_client(redis)
    try:
        version = bump_version(
            client, tenant_version_key(str(subject), tenant_id)
        )
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth.version_unavailable",
        ) from exc
    record_auth_metric(
        "auth.version_bumped",
        service="control_api",
        scope="tenant",
    )
    return version


def restore_tenant_version(
    redis: Any,
    subject: Any,
    tenant_id: Any,
    *,
    expected: int,
    previous_raw: Any,
) -> bool:
    """Compensa bump de tenant_ver após falha de persistência no DB."""
    client = _require_version_client(redis)
    try:
        restored = restore_version_if_unchanged(
            client,
            tenant_version_key(str(subject), tenant_id),
            expected=expected,
            previous_raw=previous_raw,
        )
    except RedisError as exc:
        record_auth_metric(
            "auth.version_restore_failed",
            service="control_api",
            reason="tenant_version_rollback",
        )
        logger.error(
            "auth.version_restore_failed service=control_api "
            "reason=tenant_version_rollback error=%s",
            type(exc).__name__,
        )
        return False
    return restored
