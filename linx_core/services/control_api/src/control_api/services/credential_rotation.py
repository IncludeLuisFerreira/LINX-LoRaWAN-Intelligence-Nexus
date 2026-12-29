"""Serviço de rotação gradual de credenciais derivadas por aplicação (#451)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from uuid import UUID

from fastapi import status
from linx_shared.clients.docker_provisioner import (
    DockerProvisionerClient,
    ProvisionerClientError,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import mqtt_tenant_user_version
from linx_shared.core.rabbitmq import (
    build_tenant_rabbit_url,
    tenant_namespace_regex,
    tenant_user_version,
)
from linx_shared.models.application import Application
from linx_shared.security.credential_rotation import (
    CREDENTIAL_APP_SERVICE_TOKEN,
    CREDENTIAL_MQTT,
    CREDENTIAL_RABBITMQ,
    CREDENTIAL_TYPES,
    CredentialKeyringError,
    derive_credential,
    token_fingerprint,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import CredentialRotationState
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.services.audit_service import (
    Actor,
    actor_from_principal,
    record_audit,
    system_actor,
)

TERMINAL_STATUSES = frozenset({"retired"})
NON_TERMINAL_STATUSES = frozenset({"active", "grace", "rolled_back"})

logger = logging.getLogger(__name__)


class CredentialRotationError(Exception):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize_types(
    credential_type: str | None,
    credential_types: Iterable[str] | None,
) -> list[str]:
    values: list[str] = []
    if credential_type:
        values.append(credential_type)
    if credential_types:
        values.extend(credential_types)
    if not values:
        values = list(CREDENTIAL_TYPES)
    deduped: list[str] = []
    for value in values:
        cleaned = str(value).strip()
        if cleaned not in CREDENTIAL_TYPES:
            raise CredentialRotationError(
                f"unsupported credential type: {value}",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        if cleaned not in deduped:
            deduped.append(cleaned)
    return deduped


@dataclass
class _ResolvedCredentials:
    app_service_token: str
    previous_app_service_token: str
    app_service_token_grace_until: str
    rabbit_url: str
    mqtt_username: str
    mqtt_password: str
    requested_version: int


class CredentialRotationService:
    def __init__(
        self,
        *,
        db: Session,
        rabbitmq: RabbitMQClient,
        mqtt_admin: MqttAdminClient | None,
        provisioner: DockerProvisionerClient | None,
        principal: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> None:
        self.db = db
        self.rabbitmq = rabbitmq
        self.mqtt_admin = mqtt_admin
        self.provisioner = provisioner
        self.principal = principal
        self.now = _as_utc(now) or _now()

    # ---- helpers de leitura/estado -------------------------------------
    def _lock_app(self, app_id: UUID) -> Application:
        application = self.db.get(Application, app_id, with_for_update=True)
        if application is None:
            raise CredentialRotationError(
                "Application not found!",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        return application

    def _states(
        self, app_id: UUID, credential_type: str | None = None
    ) -> list[CredentialRotationState]:
        stmt = select(CredentialRotationState).where(
            CredentialRotationState.app_id == app_id
        )
        if credential_type is not None:
            stmt = stmt.where(
                CredentialRotationState.credential_type == credential_type
            )
        stmt = stmt.order_by(
            CredentialRotationState.started_at.desc(),
            CredentialRotationState.current_version.desc(),
        )
        return list(self.db.scalars(stmt).all())

    def _non_terminal(
        self, app_id: UUID, credential_type: str
    ) -> CredentialRotationState | None:
        return self.db.scalar(
            select(CredentialRotationState)
            .where(
                CredentialRotationState.app_id == app_id,
                CredentialRotationState.credential_type == credential_type,
                CredentialRotationState.status.in_(NON_TERMINAL_STATUSES),
            )
            .with_for_update()
        )

    def _current_base_version(self, app_id: UUID, credential_type: str) -> int:
        """Última versão vigente (retired) ou 1 legado se nunca rotacionou."""
        latest_version = self.db.scalar(
            select(func.max(CredentialRotationState.current_version)).where(
                CredentialRotationState.app_id == app_id,
                CredentialRotationState.credential_type == credential_type,
            )
        )
        # Após rollback+purge, a versão anterior (rolled-back) foi removida;
        # a próxima rotação deve partir de novo da versão efetiva.
        retired = self.db.scalar(
            select(CredentialRotationState)
            .where(
                CredentialRotationState.app_id == app_id,
                CredentialRotationState.credential_type == credential_type,
                CredentialRotationState.status == "retired",
            )
            .order_by(
                CredentialRotationState.current_version.desc(),
                CredentialRotationState.started_at.desc(),
            )
            .limit(1)
        )
        if retired is None:
            return 1
        if retired.previous_version is not None and (
            retired.current_version == retired.previous_version + 1
            or retired.current_version > retired.previous_version
        ):
            # Fluxo normal: current_version é a versão ativa após purge.
            pass
        return max(int(retired.current_version), int(latest_version or 1), 1)

    def _effective_versions(
        self, app_id: UUID
    ) -> dict[str, tuple[int, int | None, datetime | None]]:
        """Retorna por tipo: (versão efetiva, versão anterior ativa, grace)."""
        result: dict[str, tuple[int, int | None, datetime | None]] = {
            credential_type: (1, None, None)
            for credential_type in CREDENTIAL_TYPES
        }
        for credential_type in CREDENTIAL_TYPES:
            non_terminal = self._non_terminal(app_id, credential_type)
            if non_terminal is not None:
                if non_terminal.status == "rolled_back":
                    effective = int(
                        non_terminal.previous_version
                        or non_terminal.current_version
                    )
                    result[credential_type] = (effective, None, None)
                else:
                    previous = (
                        int(non_terminal.previous_version)
                        if non_terminal.previous_version is not None
                        else None
                    )
                    result[credential_type] = (
                        int(non_terminal.current_version),
                        previous,
                        _as_utc(non_terminal.grace_until),
                    )
                continue
            result[credential_type] = (
                self._current_base_version(app_id, credential_type),
                None,
                None,
            )
        return result

    def _secret(self, credential_type: str, version: int) -> str:
        return settings.credential_secret_for(credential_type, version)

    def _derive(self, credential_type: str, app_id: UUID, version: int) -> str:
        return derive_credential(
            credential_type,
            str(app_id),
            self._secret(credential_type, version),
            version=version,
        )

    def _resolve_credentials(
        self,
        app_id: UUID,
        overrides: dict[str, int] | None = None,
        *,
        include_dual: bool = True,
    ) -> _ResolvedCredentials:
        versions = self._effective_versions(app_id)
        if overrides:
            for credential_type, version in overrides.items():
                current, previous, grace = versions[credential_type]
                if credential_type == CREDENTIAL_APP_SERVICE_TOKEN:
                    if version == current:
                        versions[credential_type] = (version, previous, grace)
                    else:
                        versions[credential_type] = (version, current, grace)
                else:
                    versions[credential_type] = (
                        version,
                        previous if version == current else current,
                        grace,
                    )
        return self._build_resolved(
            app_id, versions, include_dual=include_dual
        )

    def _build_resolved(
        self,
        app_id: UUID,
        versions: dict[str, tuple[int, int | None, datetime | None]],
        *,
        include_dual: bool = True,
    ) -> _ResolvedCredentials:
        token_version, token_prev_version, token_grace = versions[
            CREDENTIAL_APP_SERVICE_TOKEN
        ]
        app_token = self._derive(
            CREDENTIAL_APP_SERVICE_TOKEN, app_id, token_version
        )
        previous_token = ""
        grace_iso = ""
        if (
            include_dual
            and token_prev_version is not None
            and token_prev_version != token_version
        ):
            previous_token = self._derive(
                CREDENTIAL_APP_SERVICE_TOKEN, app_id, token_prev_version
            )
            if token_grace is not None:
                grace_iso = token_grace.isoformat()
        rabbit_version = versions[CREDENTIAL_RABBITMQ][0]
        rabbit_url = build_tenant_rabbit_url(
            str(app_id),
            self._secret(CREDENTIAL_RABBITMQ, rabbit_version),
            host=settings.rabbitmq_amqp_host or "rabbitmq:5672",
            vhost=settings.rabbitmq_vhost,
            version=rabbit_version,
        )
        mqtt_version = versions[CREDENTIAL_MQTT][0]
        mqtt_username = ""
        mqtt_password = ""
        try:
            mqtt_secret = self._secret(CREDENTIAL_MQTT, mqtt_version)
            mqtt_password = derive_credential(
                CREDENTIAL_MQTT,
                str(app_id),
                mqtt_secret,
                version=mqtt_version,
            )
            mqtt_username = mqtt_tenant_user_version(str(app_id), mqtt_version)
        except Exception:
            # MQTT pode não estar configurado em ambientes sem broker.
            mqtt_username = ""
            mqtt_password = ""
        requested_version = max(
            version for version, _prev, _grace in versions.values()
        )
        return _ResolvedCredentials(
            app_service_token=app_token,
            previous_app_service_token=previous_token,
            app_service_token_grace_until=grace_iso,
            rabbit_url=rabbit_url,
            mqtt_username=mqtt_username,
            mqtt_password=mqtt_password,
            requested_version=requested_version,
        )

    # ---- recursos externos --------------------------------------------
    def _ensure_rabbit_version(self, app_id: UUID, version: int) -> None:
        user = tenant_user_version(str(app_id), version)
        password = self._derive(CREDENTIAL_RABBITMQ, app_id, version)
        self.rabbitmq.put_user(user, password)
        self.rabbitmq.set_permissions(
            user, tenant_namespace_regex(str(app_id))
        )

    def _delete_rabbit_version(self, app_id: UUID, version: int) -> None:
        self.rabbitmq.delete_user(tenant_user_version(str(app_id), version))

    def _ensure_mqtt_version(self, app_id: UUID, version: int) -> None:
        if self.mqtt_admin is None:
            raise CredentialRotationError(
                "Mosquitto admin is not configured",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        password = self._derive(CREDENTIAL_MQTT, app_id, version)
        self.mqtt_admin.provision_tenant_version(
            str(app_id), version, password
        )

    def _delete_mqtt_version(self, app_id: UUID, version: int) -> None:
        if self.mqtt_admin is None:
            return
        self.mqtt_admin.delete_tenant_version(str(app_id), version)

    def _ensure_broker_version(
        self, app_id: UUID, credential_type: str, version: int
    ) -> None:
        if credential_type == CREDENTIAL_RABBITMQ:
            self._ensure_rabbit_version(app_id, version)
        elif credential_type == CREDENTIAL_MQTT:
            self._ensure_mqtt_version(app_id, version)

    def _delete_broker_version(
        self, app_id: UUID, credential_type: str, version: int
    ) -> None:
        if credential_type == CREDENTIAL_RABBITMQ:
            self._delete_rabbit_version(app_id, version)
        elif credential_type == CREDENTIAL_MQTT:
            self._delete_mqtt_version(app_id, version)

    def _compensate_container(
        self, app_id: UUID, credentials: _ResolvedCredentials
    ) -> bool:
        """Reconcilia o container de volta às credenciais anteriores."""
        try:
            self._reconcile_container(
                app_id,
                credentials,
                requested_version=credentials.requested_version,
            )
            return True
        except Exception:  # noqa: BLE001 - compensação best effort
            logger.warning(
                "credential rotation container compensation failed",
                extra={"app_id": str(app_id)},
            )
            return False

    def _compensate_broker_restore(
        self, app_id: UUID, credential_type: str, version: int
    ) -> bool:
        try:
            self._ensure_broker_version(app_id, credential_type, version)
            return True
        except Exception:  # noqa: BLE001 - compensação best effort
            logger.warning(
                "credential rotation broker restore compensation failed",
                extra={
                    "app_id": str(app_id),
                    "credential_type": credential_type,
                    "version": version,
                },
            )
            return False

    def _compensate_broker_delete(
        self, app_id: UUID, credential_type: str, version: int
    ) -> None:
        try:
            self._delete_broker_version(app_id, credential_type, version)
        except Exception:  # noqa: BLE001 - compensação best effort
            logger.warning(
                "credential rotation broker delete compensation failed",
                extra={
                    "app_id": str(app_id),
                    "credential_type": credential_type,
                    "version": version,
                },
            )

    def _reconcile_container(
        self,
        app_id: UUID,
        credentials: _ResolvedCredentials,
        *,
        requested_version: int,
    ) -> None:
        if self.provisioner is None:
            raise CredentialRotationError(
                "Docker provisioner is not configured",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        try:
            result = self.provisioner.provision(
                str(app_id),
                credential_version=requested_version,
                app_service_token=credentials.app_service_token,
                rabbit_url=credentials.rabbit_url,
                mqtt_username=credentials.mqtt_username,
                mqtt_password=credentials.mqtt_password,
                previous_app_service_token=(
                    credentials.previous_app_service_token
                ),
                app_service_token_grace_until=(
                    credentials.app_service_token_grace_until
                ),
            )
        except ProvisionerClientError as exc:
            raise CredentialRotationError(
                f"Failed to reconcile application container: {exc.message}",
                status_code=exc.status_code,
            ) from exc
        except ExternalServiceError as exc:
            raise CredentialRotationError(
                f"Failed to reconcile application container: {exc.message}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            ) from exc
        applied_version = int(
            getattr(result, "applied_credential_version", 0) or 0
        )
        if applied_version != int(requested_version):
            raise CredentialRotationError(
                "Provisioner did not confirm the requested credential version "
                f"(requested={requested_version}, applied={applied_version}); "
                "upgrade docker_provisioner before control_api",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        applied_fp = str(
            getattr(result, "applied_token_fingerprint", "") or ""
        )
        if (
            applied_fp
            and credentials.app_service_token
            and applied_fp != token_fingerprint(credentials.app_service_token)
        ):
            raise CredentialRotationError(
                "Provisioner applied a different app service token",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )

    # ---- auditoria -----------------------------------------------------
    def _audit(
        self,
        *,
        app_id: UUID,
        credential_type: str,
        action: str,
        from_version: int | None,
        to_version: int | None,
        result: str,
        actor: Actor | None = None,
    ) -> None:
        application = self.db.get(Application, app_id)
        tenant_id = application.tenant_id if application else None
        record_audit(
            tenant_id=tenant_id,
            actor=actor or actor_from_principal(self.principal),
            action=f"credential_rotation.{action}",
            resource_type="credential_rotation",
            resource_id=f"{app_id}:{credential_type}",
            delta={
                "app_id": str(app_id),
                "type": credential_type,
                "action": action,
                "from_version": from_version,
                "to_version": to_version,
                "result": result,
            },
        )

    # ---- expiração automática -----------------------------------------
    def _expire_state(
        self, state: CredentialRotationState, *, actor: Actor | None = None
    ) -> bool:
        """Promove/purga automaticamente uma janela expirada."""
        if state.status not in {"active", "grace"}:
            return False
        grace_until = _as_utc(state.grace_until)
        if grace_until is None or self.now < grace_until:
            return False
        app_id = state.app_id
        credential_type = state.credential_type
        previous_version = state.previous_version
        # Preserva dual/grace do token quando expira outro tipo.
        old_credentials = self._resolve_credentials(app_id, include_dual=True)
        credentials = self._resolve_credentials(
            app_id,
            include_dual=(credential_type != CREDENTIAL_APP_SERVICE_TOKEN),
        )
        container_reconciled = False
        should_delete_previous = (
            previous_version is not None
            and credential_type
            in {
                CREDENTIAL_RABBITMQ,
                CREDENTIAL_MQTT,
            }
        )
        try:
            # Reconciliar o container ANTES de remover credencial do broker.
            self._reconcile_container(
                app_id,
                credentials,
                requested_version=credentials.requested_version,
            )
            container_reconciled = True
            if should_delete_previous:
                self._delete_broker_version(
                    app_id, credential_type, int(previous_version or 0)
                )
            state.status = "retired"
            state.purged_at = self.now
            state.updated_at = self.now
            self.db.flush()
            self.db.commit()
        except ExternalServiceError as exc:
            self.db.rollback()
            if should_delete_previous and container_reconciled:
                self._compensate_broker_restore(
                    app_id, credential_type, int(previous_version or 0)
                )
            if container_reconciled:
                self._compensate_container(app_id, old_credentials)
            raise CredentialRotationError(
                f"Failed to expire credential resource: {exc.message}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            ) from exc
        except Exception:
            self.db.rollback()
            if should_delete_previous and container_reconciled:
                self._compensate_broker_restore(
                    app_id, credential_type, int(previous_version or 0)
                )
            if container_reconciled:
                self._compensate_container(app_id, old_credentials)
            raise
        self._audit(
            app_id=app_id,
            credential_type=credential_type,
            action="expire",
            from_version=previous_version,
            to_version=state.current_version,
            result="purged",
            actor=actor or system_actor("credential-rotation-expiry"),
        )
        return True

    def expire_due(self, app_id: UUID | None = None) -> int:
        """Expira janelas vencidas para a app (ou todas) e devolve contagem."""
        stmt = select(CredentialRotationState).where(
            CredentialRotationState.status.in_(("active", "grace")),
            CredentialRotationState.grace_until.is_not(None),
            CredentialRotationState.grace_until <= self.now,
        )
        if app_id is not None:
            stmt = stmt.where(CredentialRotationState.app_id == app_id)
        due = list(self.db.scalars(stmt.with_for_update()).all())
        expired = 0
        for state in due:
            if self._expire_state(state):
                expired += 1
        return expired

    # ---- ações ---------------------------------------------------------
    def start(
        self,
        app_id: UUID,
        *,
        credential_type: str | None = None,
        credential_types: Iterable[str] | None = None,
        actor: Actor | None = None,
    ) -> list[CredentialRotationState]:
        types = _normalize_types(credential_type, credential_types)
        self._lock_app(app_id)
        self.expire_due(app_id)
        self._lock_app(app_id)
        created: list[CredentialRotationState] = []
        for ctype in types:
            existing = self._non_terminal(app_id, ctype)
            if existing is not None:
                raise CredentialRotationError(
                    f"Credential rotation for {ctype} is already in status "
                    f"{existing.status}; purge it before starting again",
                    status_code=status.HTTP_409_CONFLICT,
                )
            previous_version = self._current_base_version(app_id, ctype)
            current_version = previous_version + 1
            grace_until = self.now + timedelta(
                seconds=float(settings.credential_rotation_grace_seconds)
            )
            old_credentials: _ResolvedCredentials | None = None
            created_version: int | None = None
            container_reconciled = False
            state: CredentialRotationState | None = None
            try:
                old_credentials = self._resolve_credentials(
                    app_id, include_dual=True
                )
                created_version = current_version
                if ctype == CREDENTIAL_RABBITMQ:
                    self._ensure_rabbit_version(app_id, current_version)
                elif ctype == CREDENTIAL_MQTT:
                    self._ensure_mqtt_version(app_id, current_version)
                    # Lazy purge: mantém current + previous e remove antigas.
                    older = [
                        version
                        for version in range(1, previous_version)
                        if version != previous_version
                    ]
                    if older and self.mqtt_admin is not None:
                        self.mqtt_admin.purge_versions(str(app_id), older)
                state = CredentialRotationState(
                    id=__import__("uuid").uuid4(),
                    app_id=app_id,
                    credential_type=ctype,
                    current_version=current_version,
                    previous_version=previous_version,
                    status="active",
                    started_at=self.now,
                    grace_until=grace_until,
                    created_by=(
                        (actor or actor_from_principal(self.principal)).id
                    ),
                    updated_at=self.now,
                )
                self.db.add(state)
                self.db.flush()
                overrides = {ctype: current_version}
                credentials = self._resolve_credentials(
                    app_id,
                    overrides,
                    include_dual=True,
                )
                self._reconcile_container(
                    app_id,
                    credentials,
                    requested_version=credentials.requested_version,
                )
                container_reconciled = True
                self.db.flush()
                self.db.commit()
            except IntegrityError as exc:
                self.db.rollback()
                restored = True
                if container_reconciled and old_credentials is not None:
                    restored = self._compensate_container(
                        app_id, old_credentials
                    )
                if restored:
                    self._cleanup_created(app_id, ctype, created_version)
                raise CredentialRotationError(
                    "Concurrent credential rotation start detected; retry",
                    status_code=status.HTTP_409_CONFLICT,
                ) from exc
            except CredentialRotationError:
                self.db.rollback()
                restored = True
                if container_reconciled and old_credentials is not None:
                    restored = self._compensate_container(
                        app_id, old_credentials
                    )
                if restored:
                    self._cleanup_created(app_id, ctype, created_version)
                raise
            except (CredentialKeyringError, ValueError) as exc:
                self.db.rollback()
                restored = True
                if container_reconciled and old_credentials is not None:
                    restored = self._compensate_container(
                        app_id, old_credentials
                    )
                if restored:
                    self._cleanup_created(app_id, ctype, created_version)
                raise CredentialRotationError(
                    f"Failed to derive credential secret: {exc}",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                ) from exc
            except ExternalServiceError as exc:
                self.db.rollback()
                restored = True
                if container_reconciled and old_credentials is not None:
                    restored = self._compensate_container(
                        app_id, old_credentials
                    )
                if restored:
                    self._cleanup_created(app_id, ctype, created_version)
                raise CredentialRotationError(
                    f"Failed to provision credential resource: {exc.message}",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                ) from exc
            except Exception:
                self.db.rollback()
                restored = True
                if container_reconciled and old_credentials is not None:
                    restored = self._compensate_container(
                        app_id, old_credentials
                    )
                if restored:
                    self._cleanup_created(app_id, ctype, created_version)
                raise
            assert state is not None
            created.append(state)
            self._audit(
                app_id=app_id,
                credential_type=ctype,
                action="start",
                from_version=previous_version,
                to_version=current_version,
                result="started",
                actor=actor,
            )
        return created

    def _cleanup_created(
        self, app_id: UUID, credential_type: str, version: int | None
    ) -> None:
        if version is None:
            return
        try:
            if credential_type == CREDENTIAL_RABBITMQ:
                self._delete_rabbit_version(app_id, version)
            elif credential_type == CREDENTIAL_MQTT:
                self._delete_mqtt_version(app_id, version)
        except Exception:  # noqa: BLE001 - compensação best effort
            pass

    def _get_or_fail(
        self, app_id: UUID, credential_type: str, action: str
    ) -> CredentialRotationState:
        state = self._non_terminal(app_id, credential_type)
        if state is not None:
            return state
        # Sem estado não terminal: distinguir nunca rotacionado (409) de
        # já purgado (410 para rollback).
        retired = self.db.scalar(
            select(CredentialRotationState)
            .where(
                CredentialRotationState.app_id == app_id,
                CredentialRotationState.credential_type == credential_type,
                CredentialRotationState.status == "retired",
            )
            .order_by(
                CredentialRotationState.started_at.desc(),
                CredentialRotationState.current_version.desc(),
            )
            .limit(1)
        )
        if action == "rollback" and retired is not None:
            raise CredentialRotationError(
                "Credential rotation was already purged; rollback is gone",
                status_code=status.HTTP_410_GONE,
            )
        raise CredentialRotationError(
            f"No credential rotation in progress for {credential_type}",
            status_code=status.HTTP_409_CONFLICT,
        )

    def promote(
        self,
        app_id: UUID,
        *,
        credential_type: str | None = None,
        credential_types: Iterable[str] | None = None,
        actor: Actor | None = None,
    ) -> list[CredentialRotationState]:
        types = _normalize_types(credential_type, credential_types)
        self._lock_app(app_id)
        self.expire_due(app_id)
        self._lock_app(app_id)
        promoted: list[CredentialRotationState] = []
        for ctype in types:
            state = self._get_or_fail(app_id, ctype, "promote")
            if state.status not in {"active", "grace"}:
                raise CredentialRotationError(
                    f"Cannot promote rotation in status {state.status}",
                    status_code=status.HTTP_409_CONFLICT,
                )
            previous_version = state.previous_version
            current_version = int(state.current_version)
            old_credentials = self._resolve_credentials(
                app_id, include_dual=True
            )
            # Mesma versão solicitada no payload e validada na resposta.
            credentials = self._resolve_credentials(app_id, include_dual=True)
            container_reconciled = False
            promoted_now = False
            try:
                self._reconcile_container(
                    app_id,
                    credentials,
                    requested_version=credentials.requested_version,
                )
                container_reconciled = True
                if state.status != "grace":
                    state.status = "grace"
                    state.updated_at = self.now
                    self.db.flush()
                    self.db.commit()
                    promoted_now = True
            except Exception:
                self.db.rollback()
                if container_reconciled:
                    self._compensate_container(app_id, old_credentials)
                raise
            if promoted_now:
                self._audit(
                    app_id=app_id,
                    credential_type=ctype,
                    action="promote",
                    from_version=previous_version,
                    to_version=current_version,
                    result="promoted",
                    actor=actor,
                )
            promoted.append(state)
        return promoted

    def rollback(
        self,
        app_id: UUID,
        *,
        credential_type: str | None = None,
        credential_types: Iterable[str] | None = None,
        actor: Actor | None = None,
    ) -> list[CredentialRotationState]:
        types = _normalize_types(credential_type, credential_types)
        self._lock_app(app_id)
        self.expire_due(app_id)
        self._lock_app(app_id)
        rolled: list[CredentialRotationState] = []
        for ctype in types:
            state = self._get_or_fail(app_id, ctype, "rollback")
            if state.status == "retired":
                raise CredentialRotationError(
                    "Credential rotation was already purged",
                    status_code=status.HTTP_410_GONE,
                )
            if state.status == "rolled_back":
                raise CredentialRotationError(
                    "Credential rotation is already rolled back",
                    status_code=status.HTTP_409_CONFLICT,
                )
            grace_until = _as_utc(state.grace_until)
            if grace_until is not None and self.now >= grace_until:
                # Janela vencida: expiração automática já purgou a anterior.
                self._expire_state(state)
                raise CredentialRotationError(
                    "Grace window expired; rollback is unavailable",
                    status_code=status.HTTP_410_GONE,
                )
            previous = int(state.previous_version or state.current_version)
            old_current = int(state.current_version)
            old_credentials = self._resolve_credentials(
                app_id, include_dual=True
            )
            # _effective_versions ainda vê state active/grace; resolve
            # manualmente para versão anterior (preservando dual do token).
            credentials = self._resolve_credentials_for_rollback(
                app_id, ctype, previous
            )
            container_reconciled = False
            try:
                # Restaura recurso anterior (idempotente), reconcilia o
                # container e SÓ então remove a credencial nova do broker.
                if ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}:
                    self._ensure_broker_version(app_id, ctype, previous)
                self._reconcile_container(
                    app_id,
                    credentials,
                    requested_version=credentials.requested_version,
                )
                container_reconciled = True
                if ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}:
                    self._delete_broker_version(app_id, ctype, old_current)
                state.status = "rolled_back"
                state.updated_at = self.now
                self.db.flush()
                self.db.commit()
            except ExternalServiceError as exc:
                self.db.rollback()
                # Restaura broker novo antes do container antigo.
                if (
                    ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}
                    and container_reconciled
                ):
                    self._compensate_broker_restore(app_id, ctype, old_current)
                if container_reconciled:
                    self._compensate_container(app_id, old_credentials)
                raise CredentialRotationError(
                    f"Failed to rollback credential resource: {exc.message}",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                ) from exc
            except Exception:
                self.db.rollback()
                if (
                    ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}
                    and container_reconciled
                ):
                    self._compensate_broker_restore(app_id, ctype, old_current)
                if container_reconciled:
                    self._compensate_container(app_id, old_credentials)
                raise
            self._audit(
                app_id=app_id,
                credential_type=ctype,
                action="rollback",
                from_version=old_current,
                to_version=previous,
                result="rolled_back",
                actor=actor,
            )
            rolled.append(state)
        return rolled

    def _resolve_credentials_for_rollback(
        self, app_id: UUID, credential_type: str, restore_version: int
    ) -> _ResolvedCredentials:
        preview_versions = self._effective_versions(app_id)
        # Recalcula com a versão restaurada para o tipo em rollback.
        old_versions = {
            ctype: (value[0], value[1], value[2])
            for ctype, value in preview_versions.items()
        }
        # Temporariamente deriva diretamente em vez de mutar estado no DB.
        return self._resolve_with_effective(
            app_id, old_versions, {credential_type: restore_version}
        )

    def _resolve_with_effective(
        self,
        app_id: UUID,
        base_versions: dict[str, tuple[int, int | None, datetime | None]],
        overrides: dict[str, int],
        *,
        include_token_dual: bool = True,
    ) -> _ResolvedCredentials:
        versions = dict(base_versions)
        for ctype, version in overrides.items():
            # Override explícito (rollback/purge) remove dual/grace do token;
            # para outros tipos preserva o tuple do token intacto.
            versions[ctype] = (version, None, None)
        return self._build_resolved(
            app_id, versions, include_dual=include_token_dual
        )

    def purge(
        self,
        app_id: UUID,
        *,
        credential_type: str | None = None,
        credential_types: Iterable[str] | None = None,
        actor: Actor | None = None,
    ) -> list[CredentialRotationState]:
        types = _normalize_types(credential_type, credential_types)
        self._lock_app(app_id)
        self._lock_app(app_id)
        purged: list[CredentialRotationState] = []
        for ctype in types:
            state = self._non_terminal(app_id, ctype)
            if state is None:
                retired = self.db.scalar(
                    select(CredentialRotationState)
                    .where(
                        CredentialRotationState.app_id == app_id,
                        CredentialRotationState.credential_type == ctype,
                        CredentialRotationState.status == "retired",
                    )
                    .limit(1)
                )
                if retired is not None:
                    raise CredentialRotationError(
                        "Credential rotation is already purged",
                        status_code=status.HTTP_409_CONFLICT,
                    )
                raise CredentialRotationError(
                    f"No credential rotation in progress for {ctype}",
                    status_code=status.HTTP_409_CONFLICT,
                )
            if state.status == "active":
                raise CredentialRotationError(
                    "Cannot purge an active rotation before promote/rollback",
                    status_code=status.HTTP_409_CONFLICT,
                )
            if state.status not in {"grace", "rolled_back"}:
                raise CredentialRotationError(
                    f"Cannot purge rotation in status {state.status}",
                    status_code=status.HTTP_409_CONFLICT,
                )
            previous_version = state.previous_version
            status_before = state.status
            old_credentials = self._resolve_credentials(
                app_id, include_dual=True
            )
            credentials = self._resolve_credentials_for_purge(
                app_id, ctype, state
            )
            container_reconciled = False
            try:
                # Reconciliar container ANTES de remover credencial do broker.
                self._reconcile_container(
                    app_id,
                    credentials,
                    requested_version=credentials.requested_version,
                )
                container_reconciled = True
                if ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}:
                    if status_before == "grace":
                        # Promovido: remove a versão anterior; a atual fica.
                        if previous_version is not None:
                            self._delete_broker_version(
                                app_id, ctype, int(previous_version or 0)
                            )
                    else:
                        # Rolled back: garante ausência do recurso novo;
                        # mantém a versão restaurada ativa.
                        self._delete_broker_version(
                            app_id, ctype, int(state.current_version)
                        )
                from_version = previous_version
                to_version = int(state.current_version)
                if (
                    status_before == "rolled_back"
                    and previous_version is not None
                ):
                    # Após rollback o recurso vigente é o anterior.
                    state.current_version = int(previous_version or 0)
                    state.previous_version = None
                    to_version = int(previous_version or 0)
                state.status = "retired"
                state.purged_at = self.now
                state.updated_at = self.now
                self.db.flush()
                self.db.commit()
            except ExternalServiceError as exc:
                self.db.rollback()
                if (
                    ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}
                    and status_before == "grace"
                    and previous_version is not None
                    and container_reconciled
                ):
                    self._compensate_broker_restore(
                        app_id, ctype, int(previous_version or 0)
                    )
                if container_reconciled:
                    self._compensate_container(app_id, old_credentials)
                raise CredentialRotationError(
                    f"Failed to purge credential resource: {exc.message}",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                ) from exc
            except Exception:
                self.db.rollback()
                if (
                    ctype in {CREDENTIAL_RABBITMQ, CREDENTIAL_MQTT}
                    and status_before == "grace"
                    and previous_version is not None
                    and container_reconciled
                ):
                    self._compensate_broker_restore(
                        app_id, ctype, int(previous_version or 0)
                    )
                if container_reconciled:
                    self._compensate_container(app_id, old_credentials)
                raise
            self._audit(
                app_id=app_id,
                credential_type=ctype,
                action="purge",
                from_version=from_version,
                to_version=to_version,
                result="purged",
                actor=actor or system_actor("credential-rotation-purge"),
            )
            purged.append(state)
        return purged

    def _resolve_credentials_for_purge(
        self,
        app_id: UUID,
        credential_type: str,
        state: CredentialRotationState,
    ) -> _ResolvedCredentials:
        base_versions = self._effective_versions(app_id)
        target_version = (
            int(state.previous_version)
            if state.status == "rolled_back"
            and state.previous_version is not None
            else int(state.current_version)
        )
        overrides = {credential_type: target_version}
        return self._resolve_with_effective(app_id, base_versions, overrides)

    def status(self, app_id: UUID) -> list[CredentialRotationState]:
        self._lock_app(app_id)
        self.expire_due(app_id)
        return self._states(app_id)

    def batch(
        self,
        *,
        action: str,
        app_ids: Iterable[UUID],
        credential_type: str | None = None,
        credential_types: Iterable[str] | None = None,
        actor: Actor | None = None,
    ) -> list[dict[str, Any]]:
        if action not in {"start", "promote", "rollback", "purge"}:
            raise CredentialRotationError(
                f"unsupported batch action: {action}",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        results: list[dict[str, Any]] = []
        types = _normalize_types(credential_type, credential_types)
        for app_id in app_ids:
            for ctype in types:
                try:
                    method = getattr(self, action)
                    states = method(
                        app_id,
                        credential_type=ctype,
                        actor=actor,
                    )
                    self.db.commit()
                    state = states[0] if states else None
                    results.append(
                        {
                            "app_id": str(app_id),
                            "credential_type": ctype,
                            "action": action,
                            "status": state.status if state else "ok",
                            "current_version": (
                                state.current_version if state else None
                            ),
                            "ok": True,
                        }
                    )
                except CredentialRotationError as exc:
                    self.db.rollback()
                    results.append(
                        {
                            "app_id": str(app_id),
                            "credential_type": ctype,
                            "action": action,
                            "ok": False,
                            "status_code": exc.status_code,
                            "detail": exc.message,
                        }
                    )
                except ExternalServiceError as exc:
                    self.db.rollback()
                    results.append(
                        {
                            "app_id": str(app_id),
                            "credential_type": ctype,
                            "action": action,
                            "ok": False,
                            "status_code": 502,
                            "detail": exc.message,
                        }
                    )
        return results
