"""Serviço de credenciais de API da API externa (#367).

A chave completa só existe na criação/rotação. O banco guarda apenas o
prefixo (lookup) e o HMAC-SHA256 com pepper; a validação é feita aqui e
consumida pelas rotas internas do edge.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import List

from linx_shared.db.base import SessionLocal
from linx_shared.models.api_credential import ApiCredential
from linx_shared.security.secrets import (
    HASH_VERSION,
    KEY_PREFIX,
    generate_api_key,
    hash_api_key,
    parse_api_key_prefix,
    validate_scopes,
    verify_api_key,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.redis_client import get_redis

logger = logging.getLogger(__name__)

MAX_KEY_PREFIX_ATTEMPTS = 5
LAST_USED_TTL_SECONDS = 60
CREDENTIAL_CACHE_KEY = "ext:cred:{prefix}"
LAST_USED_KEY = "ext:lastused:{credential_id}"

# Colunas devolvidas pela listagem mascarada; ``key_hash`` nunca sai aqui.
MASKED_COLUMNS = (
    ApiCredential.id,
    ApiCredential.application_id,
    ApiCredential.name,
    ApiCredential.key_prefix,
    ApiCredential.hash_version,
    ApiCredential.scopes,
    ApiCredential.expires_at,
    ApiCredential.revoked_at,
    ApiCredential.last_used_at,
    ApiCredential.rotated_from_id,
    ApiCredential.created_by,
    ApiCredential.created_at,
)


class ApiCredentialError(Exception):
    """Erro de credencial com semântica HTTP para as rotas consumidoras."""

    status_code = 400


class InvalidScopeError(ApiCredentialError):
    status_code = 422


class ExpirationInPastError(ApiCredentialError):
    status_code = 422


class CredentialNotFoundError(ApiCredentialError):
    status_code = 404


class InvalidApiKeyError(ApiCredentialError):
    status_code = 401


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ApiCredentialService:
    def __init__(
        self,
        redis_client=None,
        session_factory=SessionLocal,
        now=None,
    ) -> None:
        self._redis = redis_client or get_redis()
        self._session_factory = session_factory
        self._now = now or (lambda: datetime.now(timezone.utc))

    def create_in_session(
        self,
        session: Session,
        application_id: uuid.UUID,
        name: str,
        scopes: List[str],
        expires_at: datetime | None,
        created_by: uuid.UUID | None,
    ) -> tuple[ApiCredential, str]:
        """Valida e adiciona a credencial sem commit (onboarding atómico)."""
        scopes = list(scopes or [])
        try:
            validate_scopes(scopes)
        except ValueError as exc:
            raise InvalidScopeError(str(exc)) from exc

        now = self._now()
        if expires_at is not None and _as_utc(expires_at) <= now:
            raise ExpirationInPastError("expires_at must be in the future")

        credential, full_key = self._build_credential(
            session,
            application_id=application_id,
            name=name,
            scopes=scopes,
            expires_at=expires_at,
            created_by=created_by,
        )
        session.flush()
        return credential, full_key

    def create(
        self,
        session: Session,
        application_id: uuid.UUID,
        name: str,
        scopes: List[str],
        expires_at: datetime | None,
        created_by: uuid.UUID | None,
    ) -> tuple[ApiCredential, str]:
        credential, full_key = self.create_in_session(
            session,
            application_id=application_id,
            name=name,
            scopes=scopes,
            expires_at=expires_at,
            created_by=created_by,
        )
        session.commit()
        session.refresh(credential)
        return credential, full_key

    def list(
        self, session: Session, application_id: uuid.UUID
    ) -> List[ApiCredential]:
        rows = session.execute(
            select(*MASKED_COLUMNS)
            .where(ApiCredential.application_id == application_id)
            .order_by(ApiCredential.created_at.desc())
        ).all()
        # Instâncias transientes: sem key_hash e fora do identity map.
        return [ApiCredential(**row._mapping) for row in rows]

    def rotate(
        self, session: Session, credential_id: uuid.UUID
    ) -> tuple[ApiCredential, str]:
        old = session.get(ApiCredential, credential_id)
        if old is None:
            raise CredentialNotFoundError(
                f"credential {credential_id} not found"
            )

        now = self._now()
        # Rotação de chave expirada deve produzir chave utilizável: não herda
        # uma expiração passada (só preserva expiração nula ou futura).
        expires_at = old.expires_at
        if expires_at is not None and _as_utc(expires_at) <= now:
            expires_at = None
        new, full_key = self._build_credential(
            session,
            application_id=old.application_id,
            name=old.name,
            scopes=list(old.scopes or []),
            expires_at=expires_at,
            created_by=old.created_by,
            rotated_from_id=old.id,
        )
        if old.revoked_at is None:
            old.revoked_at = now
        session.commit()
        session.refresh(new)
        self._invalidate(old.key_prefix)
        return new, full_key

    def revoke(self, session: Session, credential_id: uuid.UUID) -> None:
        credential = session.get(ApiCredential, credential_id)
        if credential is None:
            raise CredentialNotFoundError(
                f"credential {credential_id} not found"
            )

        if credential.revoked_at is None:
            credential.revoked_at = self._now()
            session.commit()
        self._invalidate(credential.key_prefix)

    def validate(
        self, key: str, session: Session | None = None
    ) -> dict[str, object]:
        if not isinstance(key, str) or not key.startswith(KEY_PREFIX):
            raise InvalidApiKeyError("invalid API key")

        own_session = session is None
        session = session or self._session_factory()
        try:
            credential = session.scalar(
                select(ApiCredential).where(
                    ApiCredential.key_prefix == parse_api_key_prefix(key)
                )
            )
            if credential is None:
                raise InvalidApiKeyError("invalid API key")
            if not verify_api_key(
                key,
                credential.key_hash,
                settings.linx_key_pepper,
                credential.hash_version,
            ):
                raise InvalidApiKeyError("invalid API key")
            if credential.revoked_at is not None:
                raise InvalidApiKeyError("API key revoked")
            if (
                credential.expires_at is not None
                and _as_utc(credential.expires_at) <= self._now()
            ):
                raise InvalidApiKeyError("API key expired")

            return {
                "credential_id": credential.id,
                "application_id": credential.application_id,
                "scopes": list(credential.scopes or []),
                "expires_at": credential.expires_at,
            }
        finally:
            if own_session:
                session.close()

    def touch_last_used(
        self, credential_id: uuid.UUID, session: Session | None = None
    ) -> None:
        redis_key = LAST_USED_KEY.format(credential_id=credential_id)
        if not self._redis.set(
            redis_key, "1", nx=True, ex=LAST_USED_TTL_SECONDS
        ):
            return

        own_session = session is None
        session = session or self._session_factory()
        try:
            credential = session.get(ApiCredential, credential_id)
            if credential is None:
                return
            credential.last_used_at = self._now()
            session.commit()
        finally:
            if own_session:
                session.close()

    def _build_credential(
        self,
        session: Session,
        *,
        application_id: uuid.UUID,
        name: str,
        scopes: List[str],
        expires_at: datetime | None,
        created_by: uuid.UUID | None,
        rotated_from_id: uuid.UUID | None = None,
    ) -> tuple[ApiCredential, str]:
        full_key = self._generate_unique_key(session)
        credential = ApiCredential(
            application_id=application_id,
            name=name,
            key_prefix=parse_api_key_prefix(full_key),
            key_hash=hash_api_key(
                full_key, settings.linx_key_pepper, HASH_VERSION
            ),
            hash_version=HASH_VERSION,
            scopes=scopes,
            expires_at=expires_at,
            created_by=created_by,
            rotated_from_id=rotated_from_id,
        )
        session.add(credential)
        return credential, full_key

    @staticmethod
    def _generate_unique_key(session: Session) -> str:
        for _ in range(MAX_KEY_PREFIX_ATTEMPTS):
            candidate = generate_api_key()
            prefix = parse_api_key_prefix(candidate)
            exists = session.scalar(
                select(ApiCredential.id)
                .where(ApiCredential.key_prefix == prefix)
                .limit(1)
            )
            if exists is None:
                return candidate
        raise ApiCredentialError("could not generate a unique API key prefix")

    def _invalidate(self, key_prefix: str) -> None:
        self._redis.delete(CREDENTIAL_CACHE_KEY.format(prefix=key_prefix))
