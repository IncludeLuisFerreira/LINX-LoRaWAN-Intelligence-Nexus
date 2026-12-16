import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, Request, Response, status
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)

from telemetry_consumer.broadcaster import Broadcaster
from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.consumer import RabbitConsumer
from telemetry_consumer.db import (
    create_db_pool,
    insert_event,
    ping_db,
    probe_db,
)
from telemetry_consumer.grpc_server import create_tenant_agent_server
from telemetry_consumer.log_redaction import install_ticket_redaction
from telemetry_consumer.routers.telemetry import router as telemetry_router
from telemetry_consumer.rules_engine import RulesEngine, RuleViolation
from telemetry_consumer.rules_repository import RulesRepository
from telemetry_consumer.violation_reporter import (
    ViolationReporter,
    build_violation_id,
)

install_ticket_redaction()

logger = logging.getLogger(__name__)

_HEALTH_TIMEOUT_SECONDS = 2.0


def create_app(
    settings: ConsumerSettings | None = None,
    *,
    pool_factory: Callable[..., Awaitable[Any]] = create_db_pool,
    consumer_factory: Callable[..., Any] = RabbitConsumer,
    db_probe: Callable[..., Awaitable[bool]] = probe_db,
    rules_engine: RulesEngine | None = None,
    rules_repository: RulesRepository | None = None,
    violation_reporter: ViolationReporter | None = None,
) -> FastAPI:
    configure_logging("telemetry-consumer", fallback_to_text=True)
    app_settings = settings or ConsumerSettings()
    engine = rules_engine or RulesEngine()
    repository = rules_repository or RulesRepository(
        refresh_seconds=app_settings.rules_refresh_seconds,
        failure_backoff_seconds=app_settings.rules_failure_backoff_seconds,
    )
    reporter = violation_reporter or ViolationReporter.from_settings(
        app_settings
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool: Any = None
        try:
            pool = await pool_factory(
                host=app_settings.db_host,
                port=app_settings.db_port,
                user=app_settings.db_user,
                password=app_settings.db_password,
                database=app_settings.db_name,
            )
            logger.info("Pool TimescaleDB inicializado.")
        except Exception as exc:  # noqa: BLE001
            logger.warning("TimescaleDB indisponivel no startup (%s).", exc)
            pool = None
        app.state.db_pool = pool
        pool_lock = asyncio.Lock()

        async def ensure_pool() -> Any:
            current = app.state.db_pool
            if current is not None:
                return current
            async with pool_lock:
                current = app.state.db_pool
                if current is not None:
                    return current
                try:
                    current = await pool_factory(
                        host=app_settings.db_host,
                        port=app_settings.db_port,
                        user=app_settings.db_user,
                        password=app_settings.db_password,
                        database=app_settings.db_name,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "TimescaleDB indisponivel; recuperacao adiada (%s).",
                        exc,
                    )
                    return None
                app.state.db_pool = current
                logger.info("Pool TimescaleDB recuperado.")
                return current

        app.state.ensure_pool = ensure_pool

        broadcaster = Broadcaster()
        app.state.broadcaster = broadcaster

        async def handler(envelope: dict[str, Any]) -> bool:
            if envelope.get("app_id") != app_settings.app_id:
                logger.warning(
                    "envelope rejeitado: app_id %r não pertence a este "
                    "pod (%r)",
                    envelope.get("app_id"),
                    app_settings.app_id,
                )
                raise ValueError(
                    "app_id do envelope não corresponde ao APP_ID do pod"
                )
            pool = await ensure_pool()
            if pool is None:
                raise RuntimeError("database unavailable")
            inserted = await insert_event(
                pool,
                event_time=envelope["timestamp"],
                app_id=envelope["app_id"],
                dev_eui=envelope["dev_eui"],
                event_type=envelope["event_type"],
                payload=envelope["payload"],
                rssi=envelope.get("rssi"),
                snr=envelope.get("snr"),
            )
            if inserted:
                await broadcaster.broadcast(
                    {
                        "time": envelope["timestamp"],
                        "app_id": envelope["app_id"],
                        "dev_eui": envelope["dev_eui"],
                        "event_type": envelope["event_type"],
                        "payload": envelope["payload"],
                        "rssi": envelope.get("rssi"),
                        "snr": envelope.get("snr"),
                    }
                )
                await evaluate_rules(pool, envelope)
            return inserted

        async def evaluate_rules(pool: Any, envelope: dict[str, Any]) -> None:
            """Avalia as regras da app; falha nunca derruba a ingestão."""
            if not app_settings.rules_enabled:
                return
            try:
                rules = await repository.rules_for(pool, app_settings.app_id)
                if not rules:
                    return
                violations = engine.evaluate_all(
                    rules,
                    app_id=app_settings.app_id,
                    dev_eui=envelope["dev_eui"],
                    payload=envelope["payload"],
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "avaliação de regras falhou; ingestão segue: %s", exc
                )
                return
            await report_violations(envelope, violations)

        async def report_violations(
            envelope: dict[str, Any], violations: list[RuleViolation]
        ) -> None:
            """Reporta cada violação ao control_api, sem afetar a ingestão.

            Envia em paralelo para que o tempo total fique próximo de um
            ``ReportViolation`` por violação, e não a soma de timeouts quando
            o ``control_api`` fica lento (evita estourar o handler e perder
            alertas não reportados no retry).
            """
            if reporter is None or not violations:
                return

            async def report_one(violation: RuleViolation) -> None:
                violation_id = build_violation_id(
                    app_id=app_settings.app_id,
                    rule_id=violation.rule_id,
                    dev_eui=violation.dev_eui,
                    timestamp=str(envelope["timestamp"]),
                    event_type=str(envelope["event_type"]),
                )
                try:
                    await asyncio.to_thread(
                        reporter.report,
                        violation,
                        violation_id=violation_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "envio da violação da regra %s falhou; ingestão "
                        "segue: %s",
                        violation.rule_id,
                        exc,
                    )

            await asyncio.gather(
                *(report_one(violation) for violation in violations)
            )

        consumer = consumer_factory(
            app_settings, asyncio.get_running_loop(), handler
        )
        consumer.start()
        app.state.consumer = consumer

        # Receptor gRPC do agente (#418/#98). Só sobe com token configurado;
        # sem ele o control_api não conseguiria autenticar e a porta ficaria
        # exposta sem proteção.
        grpc_server: Any = None
        grpc_started = False
        app.state.tenant_agent_grpc_server = None

        try:
            if app_settings.tenant_agent_service_token.strip():
                grpc_server, bound_port = create_tenant_agent_server(
                    app_settings, ensure_pool, repository
                )
                await grpc_server.start()
                grpc_started = True
                app.state.tenant_agent_grpc_port = bound_port
                app.state.tenant_agent_grpc_server = grpc_server
                logger.info(
                    "Receptor gRPC do tenant habilitado na porta %s.",
                    bound_port,
                )
            yield
        finally:
            await asyncio.to_thread(consumer.stop)
            if grpc_started:
                await grpc_server.stop(grace=5)
            if reporter is not None:
                close = getattr(reporter, "close", None)
                if callable(close):
                    close()
            current_pool = app.state.db_pool
            if current_pool is not None:
                await current_pool.close()
                logger.info("Pool TimescaleDB encerrado.")

    app = FastAPI(lifespan=lifespan)
    install_request_id_middleware(app)
    app.state.settings = app_settings
    app.state.rules_engine = engine
    app.state.rules_repository = repository
    app.state.violation_reporter = reporter

    @app.get("/health")
    async def health(request: Request, response: Response) -> dict[str, Any]:
        state = request.app.state
        consumer_state = state.consumer.health()
        pool = state.db_pool
        if pool is None:
            try:
                pool = await asyncio.wait_for(
                    state.ensure_pool(),
                    timeout=_HEALTH_TIMEOUT_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "reconexao do pool no health falhou: %s",
                    exc,
                )
                pool = None
        db_ok = await ping_db(
            pool,
            timeout=_HEALTH_TIMEOUT_SECONDS,
        )
        if not db_ok:
            db_ok = await db_probe(
                host=app_settings.db_host,
                port=app_settings.db_port,
                user=app_settings.db_user,
                password=app_settings.db_password,
                database=app_settings.db_name,
                timeout=_HEALTH_TIMEOUT_SECONDS,
            )
        mqtt_ok = bool(consumer_state["rabbitmq_connected"])
        healthy = db_ok and mqtt_ok
        if not healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        rules_stats = state.rules_engine.stats.snapshot()
        if reporter is not None:
            reporter_stats = reporter.stats.snapshot()
        else:
            reporter_stats = {"reported": 0, "failed": 0}
        return {
            "status": "ok" if healthy else "degraded",
            "db": db_ok,
            "db_ok": db_ok,
            "mqtt": mqtt_ok,
            "rabbitmq_connected": mqtt_ok,
            "processed": consumer_state["processed"],
            "failed": consumer_state["failed"],
            "dead_lettered": consumer_state["dead_lettered"],
            "reconnects": consumer_state["reconnects"],
            "last_processed_at": consumer_state["last_processed_at"],
            "ws_connections": state.broadcaster.count,
            "rules_evaluated": rules_stats["evaluated"],
            "violations": rules_stats["violations"],
            "rule_errors": rules_stats["errors"],
            "alerts_reported": reporter_stats["reported"],
            "alerts_report_failed": reporter_stats["failed"],
        }

    app.include_router(telemetry_router)

    return app


app = create_app()
