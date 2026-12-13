"""Cache Redis das credenciais validadas pelo edge (#367).

Cache é best-effort: falha do Redis nunca deve transformar uma chave válida
em ``401``; nesses casos o edge simplesmente consulta o ``control_api``.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from integration_edge.config import settings
from integration_edge.redis_client import get_redis

logger = logging.getLogger(__name__)

CREDENTIAL_CACHE_KEY = "ext:cred:{prefix}"


class CredentialCache:
    def __init__(self, client=None, ttl_seconds: int | None = None) -> None:
        self._client = client
        self._ttl = (
            settings.ext_cache_ttl_seconds
            if ttl_seconds is None
            else ttl_seconds
        )

    @property
    def client(self):
        if self._client is None:
            self._client = get_redis()
        return self._client

    @staticmethod
    def _key(prefix: str) -> str:
        return CREDENTIAL_CACHE_KEY.format(prefix=prefix)

    def get(self, prefix: str) -> dict[str, Any] | None:
        raw = self.client.get(self._key(prefix))
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("discarding malformed credential cache entry")
            self.invalidate(prefix)
            return None
        if not isinstance(value, dict):
            self.invalidate(prefix)
            return None
        return value

    def set(self, prefix: str, credential: dict[str, Any]) -> None:
        self.client.set(
            self._key(prefix),
            json.dumps(credential, default=str),
            ex=self._ttl,
        )

    def invalidate(self, prefix: str) -> None:
        self.client.delete(self._key(prefix))
