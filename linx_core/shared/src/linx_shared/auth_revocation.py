"""Estado compartilhado de revogação/versionamento de tokens (#446).

O Redis é o armazenamento de versões e denylists usado pelo ``identity_api``
(emissão) e pelo ``control_api`` (validação). A política de memória do Redis
precisa ser ``noeviction``: chave de versão ausente é interpretada como versão
0 (compatível com tokens legados), então uma evicção faria um token antigo
voltar a ser aceito. O TTL das chaves de versão é maior que o TTL do refresh
token (7 dias) para que a chave sobreviva enquanto qualquer token emitido
antes dela puder existir.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any

from redis.exceptions import RedisError  # type: ignore[import-not-found]

logger = logging.getLogger(__name__)

REFRESH_REVOKED_KEY_PREFIX = "refresh:revoked"
SID_REVOKED_KEY_PREFIX = "auth:sid:revoked"
USER_VERSION_KEY_PREFIX = "auth:ver"
TENANT_VERSION_KEY_PREFIX = "auth:tenant_ver"

ACCESS_TOKEN_TTL_SECONDS = 15 * 60
REFRESH_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
# Maior que access + refresh: o refresh vive 7 dias; a versão precisa
# sobreviver a qualquer token emitido antes do bump.
AUTH_VERSION_TTL_SECONDS = 8 * 24 * 60 * 60
SID_REVOKED_TTL_SECONDS = ACCESS_TOKEN_TTL_SECONDS

REQUIRED_REDIS_POLICY = "noeviction"

_METRICS: defaultdict[str, int] = defaultdict(int)
_METRICS_LOCK = threading.Lock()


def record_auth_metric(event: str, **fields: Any) -> None:
    """Contador dedicado em processo + log estruturado do evento."""
    with _METRICS_LOCK:
        _METRICS[event] += 1
    if fields:
        extra = " ".join(f"{key}={value}" for key, value in fields.items())
        logger.info("auth.metric event=%s %s", event, extra)
    else:
        logger.info("auth.metric event=%s", event)


def get_auth_metric(event: str) -> int:
    with _METRICS_LOCK:
        return _METRICS[event]


def reset_auth_metrics() -> None:
    with _METRICS_LOCK:
        _METRICS.clear()


def refresh_revoked_key(jti: str) -> str:
    return f"{REFRESH_REVOKED_KEY_PREFIX}:{jti}"


def sid_revoked_key(sid: str) -> str:
    return f"{SID_REVOKED_KEY_PREFIX}:{sid}"


def user_version_key(subject: str) -> str:
    return f"{USER_VERSION_KEY_PREFIX}:{subject}"


def tenant_version_key(subject: str, tenant_id: Any) -> str:
    return f"{TENANT_VERSION_KEY_PREFIX}:{subject}:{tenant_id}"


def read_version(redis: Any, key: str) -> int:
    """Lê a versão; chave ausente equivale a 0 (ver docstring do módulo)."""
    raw = redis.get(key)
    if raw is None:
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise RedisError(f"invalid version value for {key}") from exc


def write_version(
    redis: Any,
    key: str,
    version: int,
    *,
    ttl_seconds: int = AUTH_VERSION_TTL_SECONDS,
) -> None:
    """Grava o valor exato da versão (DB é verdade para ``auth:ver``)."""
    redis.set(key, str(int(version)), ex=ttl_seconds)


def bump_version(
    redis: Any,
    key: str,
    *,
    ttl_seconds: int = AUTH_VERSION_TTL_SECONDS,
) -> int:
    """Incrementa a versão e renova o TTL; erro de Redis propaga."""
    version = int(redis.incr(key))
    redis.expire(key, ttl_seconds)
    return version


def restore_version_if_unchanged(
    redis: Any,
    key: str,
    *,
    expected: int,
    previous_raw: Any,
    ttl_seconds: int = AUTH_VERSION_TTL_SECONDS,
) -> bool:
    """Compensa rollback de bump somente se o valor ainda for o escrito.

    ``previous_raw`` é o valor bruto anterior (``None`` restaura ausência).
    Se outra requisição já incrementou a chave, não sobrescreve (retorna
    ``False``).
    """
    current_raw = redis.get(key)
    current = (
        None
        if current_raw is None
        else (
            current_raw.decode()
            if isinstance(current_raw, bytes)
            else str(current_raw)
        )
    )
    if current != str(int(expected)):
        return False
    if previous_raw is None:
        redis.delete(key)
    else:
        previous = (
            previous_raw.decode()
            if isinstance(previous_raw, bytes)
            else str(previous_raw)
        )
        redis.set(key, previous, ex=ttl_seconds)
    return True


def snapshot_version_raw(redis: Any, key: str) -> Any:
    """Valor bruto atual da chave (para compensação de rollback)."""
    return redis.get(key)


def claim_version(claims: dict[str, Any], name: str = "ver") -> int:
    """Versão embutida no token; ausente/inválida em token legado = 0."""
    raw = claims.get(name, 0)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def claim_tenant_version(claims: dict[str, Any], tenant_id: Any) -> int:
    """Versão do vínculo tenant embutida na claim ``tenant_ver``."""
    mapping = claims.get("tenant_ver")
    if not isinstance(mapping, dict):
        return 0
    raw = mapping.get(str(tenant_id), 0)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def verify_redis_noeviction_policy(redis: Any) -> str:
    """Falha se a política ativa do Redis não for ``noeviction``.

    Chave de versão evictada viraria miss=0, aceitando tokens antigos; por
    isso a política é obrigatória, não um aviso.
    """
    try:
        config = redis.config_get("maxmemory-policy")
    except RedisError as exc:
        logger.error(
            "auth.redis_policy_check_failed error=%s", type(exc).__name__
        )
        raise RuntimeError(
            "Unable to verify Redis maxmemory-policy=noeviction"
        ) from exc
    policy = (
        config.get("maxmemory-policy") if isinstance(config, dict) else None
    )
    if policy != REQUIRED_REDIS_POLICY:
        logger.error(
            "auth.redis_policy_invalid policy=%s required=%s",
            policy,
            REQUIRED_REDIS_POLICY,
        )
        raise RuntimeError(
            "Redis maxmemory-policy must be 'noeviction' " f"(got {policy!r})"
        )
    logger.info("auth.redis_policy_verified policy=%s", policy)
    return str(policy)
