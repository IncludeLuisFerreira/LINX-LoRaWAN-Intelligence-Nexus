import logging
from uuid import UUID

import grpc
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.models.application_instance import ApplicationInstance
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import Rule
from control_api.services.app_token_verification import (
    derive_effective_app_service_token,
)

logger = logging.getLogger(__name__)


class RuleSyncError(RuntimeError):
    """Falha de replicação que deve ser persistida e tentada novamente."""


class TenantAgentTargetResolver:
    def resolve(self, application_id: UUID, db: Session | None) -> str:
        if settings.tenant_agent_grpc_target:
            return settings.tenant_agent_grpc_target
        if db is None:
            raise RuleSyncError("tenant agent endpoint unavailable")
        instance = db.scalar(
            select(ApplicationInstance).where(
                ApplicationInstance.app_id == application_id
            )
        )
        if instance is None or not instance.host:
            raise RuleSyncError("tenant agent endpoint unavailable")
        return f"{instance.host}:{settings.tenant_agent_grpc_port}"


class RuleSyncClient:
    def __init__(
        self,
        resolver: TenantAgentTargetResolver | None = None,
        target_override: str | None = None,
        timeout: float | None = None,
        app_service_token_pepper: str | None = None,
        allow_insecure: bool | None = None,
    ) -> None:
        self._resolver = resolver or TenantAgentTargetResolver()
        self._target_override = target_override
        self._timeout = (
            timeout
            if timeout is not None
            else settings.tenant_agent_grpc_timeout_seconds
        )
        self._app_service_token_pepper = (
            app_service_token_pepper
            if app_service_token_pepper is not None
            else settings.app_service_token_pepper
        )
        self._allow_insecure = (
            allow_insecure
            if allow_insecure is not None
            else settings.tenant_agent_grpc_allow_insecure
        )

    def _metadata(
        self, application_id: UUID, db: Session | None = None
    ) -> list[tuple[str, str]]:
        if self._app_service_token_pepper:
            # Compatibilidade: pepper explícito injetado (testes/legado).
            if (
                db is None
                and self._app_service_token_pepper
                == (settings.app_service_token_pepper or "").strip()
            ):
                try:
                    token = derive_effective_app_service_token(
                        str(application_id), db
                    )
                except ValueError as exc:
                    raise RuleSyncError(
                        "APP_SERVICE_TOKEN_PEPPER is not configured"
                    ) from exc
                return [("authorization", f"Bearer {token}")]
            from linx_shared.security.secrets import derive_app_service_token

            token = derive_app_service_token(
                str(application_id), self._app_service_token_pepper
            )
            return [("authorization", f"Bearer {token}")]
        try:
            token = derive_effective_app_service_token(str(application_id), db)
        except ValueError as exc:
            raise RuleSyncError(
                "APP_SERVICE_TOKEN_PEPPER is not configured"
            ) from exc
        return [("authorization", f"Bearer {token}")]

    def sync(self, rule: Rule, db: Session | None) -> None:
        metadata = self._metadata(rule.application_id, db)
        if not self._allow_insecure:
            raise RuleSyncError(
                "refusing to send tenant service token over insecure gRPC; "
                "configure TLS or set TENANT_AGENT_GRPC_ALLOW_INSECURE=true"
            )
        target = self._target_override or self._resolver.resolve(
            rule.application_id, db
        )
        request = linx_agent_pb2.Rule(  # type: ignore[attr-defined]
            id=str(rule.id),
            sensor_field=rule.sensor_field,
            operator=rule.operator,
            threshold=rule.threshold,
            action_type=rule.action_type,
        )
        channel = grpc.insecure_channel(target)
        try:
            stub = linx_agent_pb2_grpc.AgentBridgeStub(channel)
            ack = stub.SyncRule(
                request,
                timeout=self._timeout,
                metadata=metadata,
            )
        except grpc.RpcError as exc:
            code = exc.code() if hasattr(exc, "code") else "UNKNOWN"
            details = exc.details() if hasattr(exc, "details") else str(exc)
            raise RuleSyncError(
                f"SyncRule failed ({code}): {details}"
            ) from exc
        finally:
            channel.close()

        if not ack.ok:
            raise RuleSyncError(ack.error or "SyncRule rejected")

    def delete(
        self,
        rule_id: UUID,
        application_id: UUID,
        db: Session | None,
    ) -> None:
        """Replica a exclusão da regra ao agente do tenant (#418)."""
        metadata = self._metadata(application_id, db)
        if not self._allow_insecure:
            raise RuleSyncError(
                "refusing to send tenant service token over insecure gRPC; "
                "configure TLS or set TENANT_AGENT_GRPC_ALLOW_INSECURE=true"
            )
        target = self._target_override or self._resolver.resolve(
            application_id, db
        )
        request = linx_agent_pb2.RuleId(  # type: ignore[attr-defined]
            id=str(rule_id),
        )
        channel = grpc.insecure_channel(target)
        try:
            stub = linx_agent_pb2_grpc.AgentBridgeStub(channel)
            ack = stub.DeleteRule(
                request,
                timeout=self._timeout,
                metadata=metadata,
            )
        except grpc.RpcError as exc:
            code = exc.code() if hasattr(exc, "code") else "UNKNOWN"
            details = exc.details() if hasattr(exc, "details") else str(exc)
            raise RuleSyncError(
                f"DeleteRule failed ({code}): {details}"
            ) from exc
        finally:
            channel.close()

        if not ack.ok:
            raise RuleSyncError(ack.error or "DeleteRule rejected")
