"""Verificação do APP_SERVICE_TOKEN com dual grace versionado (#451)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from linx_shared.db.base import SessionLocal
from linx_shared.security.credential_rotation import (
    CREDENTIAL_APP_SERVICE_TOKEN,
    derive_credential,
    verify_app_service_token_rotation,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import CredentialRotationState


def _parse_app_id(app_id: str) -> UUID | None:
    try:
        return UUID(str(app_id))
    except (ValueError, TypeError):
        return None


def _pepper_for(version: int) -> str | None:
    try:
        return settings.credential_secret_for(
            CREDENTIAL_APP_SERVICE_TOKEN, version
        )
    except Exception:
        return None


def effective_token_version(app_id: str, db: Session | None = None) -> int:
    """Versão efetiva do APP_SERVICE_TOKEN (fallback v1 legado)."""
    parsed = _parse_app_id(app_id)
    if parsed is None:
        return 1
    owns_session = db is None
    session = db
    if session is None:
        try:
            session = SessionLocal()
        except Exception:
            return 1
    try:
        state = session.scalar(
            select(CredentialRotationState)
            .where(
                CredentialRotationState.app_id == parsed,
                CredentialRotationState.credential_type
                == CREDENTIAL_APP_SERVICE_TOKEN,
            )
            .order_by(
                CredentialRotationState.status.in_(
                    ("active", "grace", "rolled_back")
                ).desc(),
                CredentialRotationState.started_at.desc(),
                CredentialRotationState.current_version.desc(),
            )
            .limit(1)
        )
        if state is None:
            return 1
        if state.status == "rolled_back":
            return int(state.previous_version or state.current_version)
        return int(state.current_version)
    except Exception:
        return 1
    finally:
        if owns_session and session is not None:
            try:
                session.close()
            except Exception:
                pass


def derive_effective_app_service_token(
    app_id: str, db: Session | None = None
) -> str:
    """Deriva o token efetivo (versão atual) para chamadas de saída."""
    version = effective_token_version(app_id, db)
    pepper = _pepper_for(version)
    if not pepper:
        raise ValueError("APP_SERVICE_TOKEN_PEPPER is not configured")
    return derive_credential(
        CREDENTIAL_APP_SERVICE_TOKEN, str(app_id), pepper, version=version
    )


def verify_app_service_token(
    app_id: str,
    provided_token: str,
    *,
    db: Session | None = None,
    now: datetime | None = None,
) -> bool:
    """Aceita pepper atual e, na janela de grace, o pepper anterior.

    Depois de ``grace_until`` (ou após purge) o token anterior é rejeitado.
    """
    if not provided_token:
        return False
    parsed = _parse_app_id(app_id)
    if parsed is None:
        return False
    owns_session = db is None
    session = db
    if session is None:
        try:
            session = SessionLocal()
        except Exception:
            session = None
    state: CredentialRotationState | None = None
    try:
        if session is not None:
            state = session.scalar(
                select(CredentialRotationState)
                .where(
                    CredentialRotationState.app_id == parsed,
                    CredentialRotationState.credential_type
                    == CREDENTIAL_APP_SERVICE_TOKEN,
                )
                .order_by(
                    CredentialRotationState.status.in_(
                        ("active", "grace", "rolled_back")
                    ).desc(),
                    CredentialRotationState.started_at.desc(),
                    CredentialRotationState.current_version.desc(),
                )
                .limit(1)
            )
    except Exception:
        state = None
    finally:
        if owns_session and session is not None:
            try:
                session.close()
            except Exception:
                pass

    reference = now or datetime.now(timezone.utc)
    if state is None:
        pepper = (
            _pepper_for(1) or (settings.app_service_token_pepper or "").strip()
        )
        if not pepper:
            return False
        return verify_app_service_token_rotation(
            provided_token,
            str(app_id),
            current_pepper=pepper,
            current_version=1,
            now=reference,
        )

    if state.status == "retired":
        version = int(state.current_version)
        retired_pepper = _pepper_for(version)
        if not retired_pepper:
            return False
        return verify_app_service_token_rotation(
            provided_token,
            str(app_id),
            current_pepper=retired_pepper,
            current_version=version,
            now=reference,
        )

    if state.status == "rolled_back":
        version = int(state.previous_version or state.current_version)
        rolled_back_pepper = _pepper_for(version)
        if not rolled_back_pepper:
            return False
        return verify_app_service_token_rotation(
            provided_token,
            str(app_id),
            current_pepper=rolled_back_pepper,
            current_version=version,
            now=reference,
        )

    current_version = int(state.current_version)
    current_pepper = _pepper_for(current_version)
    if not current_pepper:
        return False
    previous_version = (
        int(state.previous_version)
        if state.previous_version is not None
        else None
    )
    previous_pepper = (
        _pepper_for(previous_version) if previous_version is not None else None
    )
    grace_until = state.grace_until
    if grace_until is not None and grace_until.tzinfo is None:
        grace_until = grace_until.replace(tzinfo=timezone.utc)
    return verify_app_service_token_rotation(
        provided_token,
        str(app_id),
        current_pepper=current_pepper,
        current_version=current_version,
        previous_pepper=previous_pepper,
        previous_version=previous_version,
        grace_until=grace_until,
        now=reference,
    )
