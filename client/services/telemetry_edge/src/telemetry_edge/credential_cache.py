"""Cache local da credencial de leitura externa do tenant.

O ``control_api`` é dono do ciclo de vida da credencial. O edge sincroniza
periodicamente o estado/hash da aplicação do processo e valida cada requisição
localmente, sem chamar o ``control_api`` por requisição. Em falha de
sincronização o último estado conhecido é preservado; sem nenhum estado
conhecido o cache falha fechado.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote

import httpx

from telemetry_edge.config import ConsumerSettings

logger = logging.getLogger(__name__)

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
CREDENTIAL_PATH = (
    "/internal/v1/applications/{app_id}/telemetry-read-credential"
)
DEFAULT_TTL_SECONDS = 30.0
DEFAULT_RETRY_SECONDS = 1.0


@dataclass(frozen=True)
class CredentialState:
    enabled: bool
    token_hash: str | None
    token_prefix: str | None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class CredentialCache:
    """Estado local da credencial, sincronizado com TTL curto."""

    def __init__(
        self,
        app_settings: ConsumerSettings,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float | None = None,
        retry_seconds: float | None = None,
    ) -> None:
        self._settings = app_settings
        self._client = client
        self._owns_client = client is None
        self._clock = clock
        self._ttl = float(
            ttl_seconds
            if ttl_seconds is not None
            else app_settings.telemetry_credential_ttl_seconds
        )
        self._retry = float(
            retry_seconds
            if retry_seconds is not None
            else app_settings.telemetry_credential_retry_seconds
        )
        self._state: CredentialState | None = None
        self._next_refresh_at: float | None = None
        self._failures = 0

    @property
    def state(self) -> CredentialState | None:
        return self._state

    def _credential_url(self) -> str:
        base = self._settings.control_api_url.rstrip("/")
        path = CREDENTIAL_PATH.format(
            app_id=quote(self._settings.app_id, safe="")
        )
        return f"{base}{path}"

    def _headers(self) -> dict[str, str]:
        return {
            EDGE_SERVICE_TOKEN_HEADER: self._settings.edge_service_token,
            APP_ID_HEADER: self._settings.app_id,
        }

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def _parse(payload: Any) -> CredentialState:
        if not isinstance(payload, dict):
            raise ValueError("credential payload must be an object")
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("credential payload enabled must be a boolean")
        token_hash = payload.get("token_hash")
        if token_hash is not None and not isinstance(token_hash, str):
            raise ValueError("credential payload token_hash must be str|null")
        token_prefix = payload.get("token_prefix")
        if token_prefix is not None and not isinstance(token_prefix, str):
            raise ValueError(
                "credential payload token_prefix must be str|null"
            )
        return CredentialState(
            enabled=enabled,
            token_hash=token_hash,
            token_prefix=token_prefix,
        )

    async def _fetch(self) -> CredentialState:
        client = self._http_client()
        response = await client.get(
            self._credential_url(), headers=self._headers()
        )
        if response.status_code != 200:
            raise ValueError(
                f"credential sync returned {response.status_code}"
            )
        return self._parse(response.json())

    async def refresh(self, *, force: bool = False) -> bool:
        """Sincroniza o estado; respeita o TTL e mantém o último em erro."""
        now = self._clock()
        if (
            not force
            and self._next_refresh_at is not None
            and now < self._next_refresh_at
        ):
            return False
        try:
            state = await self._fetch()
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            backoff = min(
                self._ttl,
                self._retry * (2 ** min(self._failures - 1, 10)),
            )
            self._next_refresh_at = self._clock() + backoff
            logger.warning(
                "falha ao sincronizar credencial de leitura externa: %s",
                type(exc).__name__,
            )
            return False
        self._state = state
        self._failures = 0
        self._next_refresh_at = self._clock() + self._ttl
        return True

    def is_authorized(self, token: str) -> tuple[int, str | None]:
        """Valida o token localmente contra o hash em cache."""
        if not token:
            return 401, "Missing credential"
        state = self._state
        if state is None:
            return 401, "Credential unavailable"
        if not state.enabled:
            return 403, "Integration disabled"
        if not state.token_hash:
            return 401, "Invalid credential"
        digest = hash_token(token)
        if not secrets.compare_digest(digest, state.token_hash):
            return 401, "Invalid credential"
        return 200, None

    async def run(self) -> None:
        """Task de refresh periódico (sem chamadas por requisição)."""
        try:
            while True:
                await self.refresh()
                target = self._next_refresh_at
                delay = (
                    self._retry
                    if target is None
                    else max(0.0, target - self._clock())
                )
                await asyncio.sleep(delay)
        finally:
            await self.close()
