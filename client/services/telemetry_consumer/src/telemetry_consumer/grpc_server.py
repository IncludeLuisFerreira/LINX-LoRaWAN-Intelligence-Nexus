"""Receptor gRPC do agente do tenant (#418/#98).

O ``control_api`` é o emissor de ``SyncRule``/``DeleteRule``; este servidor
aplica as mudanças na tabela ``rules`` do TimescaleDB do tenant e invalida o
cache do :class:`RulesRepository`, para que o motor de regras veja a versão
nova (ou a remoção) sem esperar o TTL.

Autenticação: metadado ``authorization: Bearer <APP_SERVICE_TOKEN>``,
derivado da ``APP_ID`` da aplicação, comparado em tempo constante e com falha
fechada. O servidor só é iniciado quando o token está configurado, então
nenhuma porta fica aberta sem autenticação.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable, Iterable
from typing import Any
from uuid import UUID

import grpc
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc

from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.rules_engine import (
    RuleError,
    coerce_number,
    normalize_operator,
)
from telemetry_consumer.rules_repository import RulesRepository

logger = logging.getLogger(__name__)

# Os stubs gerados não publicam tipos; o alias concentra o ignore do mypy.
Ack = linx_agent_pb2.Ack  # type: ignore[attr-defined]

_MAX_FIELD_LENGTH = 100
_MAX_ACTION_TYPE_LENGTH = 20

UPSERT_RULE_QUERY = """
    INSERT INTO rules (
        id, app_id, sensor_field, operator, threshold, action_type
    )
    VALUES ($1, $2, $3, $4, $5, $6)
    ON CONFLICT (id) DO UPDATE SET
        sensor_field = EXCLUDED.sensor_field,
        operator = EXCLUDED.operator,
        threshold = EXCLUDED.threshold,
        action_type = EXCLUDED.action_type
    WHERE rules.app_id = EXCLUDED.app_id
    RETURNING id
"""

DELETE_RULE_QUERY = "DELETE FROM rules WHERE id = $1 AND app_id = $2"

EnsurePool = Callable[[], Awaitable[Any]]


def _extract_bearer_token(
    invocation_metadata: Iterable[tuple[str, str]] | None,
) -> str | None:
    """Retorna o token do metadado ``authorization: Bearer <token>``."""
    prefix = "Bearer "
    prefix_len = len(prefix)
    for key, value in invocation_metadata or ():
        if key.lower() == "authorization" and value.startswith(prefix):
            return value[prefix_len:].strip()
    return None


def validate_rule(request: Any) -> str | None:
    """Valida um ``SyncRule`` e devolve a mensagem de erro, se houver."""
    try:
        UUID(str(request.id))
    except ValueError:
        return "invalid rule id"
    if (
        not request.sensor_field
        or len(request.sensor_field) > _MAX_FIELD_LENGTH
    ):
        return "invalid sensor_field"
    if not request.action_type or (
        len(request.action_type) > _MAX_ACTION_TYPE_LENGTH
    ):
        return "invalid action_type"
    try:
        normalize_operator(request.operator)
    except RuleError as exc:
        return str(exc)
    if coerce_number(request.threshold) is None:
        return "invalid threshold"
    return None


class TenantAgentServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    """Aplica ``SyncRule`` e ``DeleteRule`` na base do tenant."""

    def __init__(
        self,
        *,
        app_id: str,
        app_service_token: str,
        ensure_pool: EnsurePool,
        repository: RulesRepository,
    ) -> None:
        self._app_id = app_id
        self._app_service_token = (app_service_token or "").strip()
        self._ensure_pool = ensure_pool
        self._repository = repository

    async def _authorize(self, context: Any) -> None:
        provided = _extract_bearer_token(context.invocation_metadata()) or ""
        expected = self._app_service_token
        if not expected or not secrets.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            logger.error("Chamada gRPC recusada: token inválido ou ausente.")
            await context.abort(
                grpc.StatusCode.UNAUTHENTICATED, "Not authorized"
            )

    async def SyncRule(self, request: Any, context: Any) -> Any:
        await self._authorize(context)
        error = validate_rule(request)
        if error is not None:
            logger.warning("SyncRule rejeitado: %s", error)
            return Ack(ok=False, error=error)

        pool = await self._ensure_pool()
        if pool is None:
            return Ack(ok=False, error="database unavailable")
        try:
            async with pool.acquire() as connection:
                stored_id = await connection.fetchval(
                    UPSERT_RULE_QUERY,
                    UUID(str(request.id)),
                    self._app_id,
                    request.sensor_field,
                    normalize_operator(request.operator),
                    coerce_number(request.threshold),
                    request.action_type,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("falha ao aplicar SyncRule")
            return Ack(ok=False, error=str(exc)[:500])

        if stored_id is None:
            logger.warning(
                "SyncRule rejeitado: regra %s pertence a outra aplicação",
                request.id,
            )
            return Ack(ok=False, error="rule belongs to another application")

        self._repository.invalidate()
        logger.info("regra sincronizada id=%s", request.id)
        return Ack(ok=True)

    async def DeleteRule(self, request: Any, context: Any) -> Any:
        await self._authorize(context)
        try:
            rule_id = UUID(str(request.id))
        except ValueError:
            return Ack(ok=False, error="invalid rule id")

        pool = await self._ensure_pool()
        if pool is None:
            return Ack(ok=False, error="database unavailable")
        try:
            async with pool.acquire() as connection:
                await connection.execute(
                    DELETE_RULE_QUERY, rule_id, self._app_id
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("falha ao aplicar DeleteRule")
            return Ack(ok=False, error=str(exc)[:500])

        self._repository.invalidate()
        logger.info("regra removida id=%s", request.id)
        return Ack(ok=True)


def create_tenant_agent_server(
    settings: ConsumerSettings,
    ensure_pool: EnsurePool,
    repository: RulesRepository,
) -> tuple[grpc.aio.Server, int]:
    """Cria o servidor gRPC (sem iniciar) e devolve a porta vinculada."""
    server = grpc.aio.server()
    servicer = TenantAgentServicer(
        app_id=settings.app_id,
        app_service_token=settings.app_service_token,
        ensure_pool=ensure_pool,
        repository=repository,
    )
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    address = (
        f"{settings.tenant_agent_grpc_host}:"
        f"{settings.tenant_agent_grpc_port}"
    )
    bound_port = server.add_insecure_port(address)
    if bound_port == 0:
        raise RuntimeError(f"não foi possível vincular o gRPC em {address}")
    return server, bound_port
