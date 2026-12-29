import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Response, status
from linx_shared.auth_revocation import verify_redis_noeviction_policy
from linx_shared.db.base import SessionLocal, get_db
from linx_shared.grpc import linx_agent_pb2_grpc
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import (
    ensure_service_token_configured,
    require_access_token,
)
from control_api.config import settings
from control_api.container_monitor import (
    ContainerDownMonitor,
    PahoContainerDownPublisher,
)
from control_api.dependencies import (
    close_canonical_publisher,
    close_chirpstack_client,
    get_chirpstack_client,
    get_rabbitmq_client,
    get_rule_sync_service,
)
from control_api.downlink_worker import DownlinkRetryWorker
from control_api.models import RuleDeletion
from control_api.notifications_client import (
    NotificationsClient,
    ensure_notifications_configured,
)
from control_api.observability.queues import QueueMetricsCollector
from control_api.redis_client import get_redis
from control_api.routes.alerts import router as alerts_router
from control_api.routes.api_credentials import router as api_credentials_router
from control_api.routes.application import router as application_router
from control_api.routes.application_status import (
    router as application_status_router,
)
from control_api.routes.audit import router as audit_router
from control_api.routes.board_integrations import (
    router as board_integrations_router,
)
from control_api.routes.credential_rotations import (
    router as credential_rotations_router,
)
from control_api.routes.device_profile import router as device_profile_router
from control_api.routes.devices import router as devices_router
from control_api.routes.downlinks import router as downlinks_router
from control_api.routes.external import router as external_router
from control_api.routes.gateways import router as gateways_router
from control_api.routes.ingest.router import router as ingest_router
from control_api.routes.internal import router as internal_router
from control_api.routes.internal_credentials import (
    router as internal_credentials_router,
)
from control_api.routes.jobs import router as jobs_router
from control_api.routes.membership import router as membership_router
from control_api.routes.network_connections import (
    router as network_connections_router,
)
from control_api.routes.notification_contacts import (
    router as notification_contacts_router,
)
from control_api.routes.observability import router as observability_router
from control_api.routes.onboarding import router as onboarding_router
from control_api.routes.rules import router as rules_router
from control_api.routes.sensor_types import router as sensor_types_router
from control_api.routes.tenant import router as tenant_router
from control_api.routes.usage import internal_router as usage_internal_router
from control_api.routes.usage import router as usage_router
from control_api.routes.webhooks import router as webhooks_router
from control_api.routes.webhooks_jwt import router as webhooks_jwt_router
from control_api.services.features import (
    FeatureDisabledError,
    feature_disabled_exception_handler,
)
from control_api.services.plan_limits import (
    PlanLimitError,
    plan_limit_exception_handler,
)
from control_api.services.quota import (
    QuotaError,
    quota_exception_handler,
)

logger = logging.getLogger(__name__)
DOWNLINK_WORKER_SHUTDOWN_TIMEOUT_SECONDS = 15.0


@asynccontextmanager
async def lifespan(_app: FastAPI):
    grpc_server = None
    grpc_started = False
    stop_event = asyncio.Event()
    task = None
    downlink_task = None
    monitor_task = None
    queue_sampling_task = None
    notifier = None

    ensure_service_token_configured()
    if settings.environment == "production":
        verify_redis_noeviction_policy(get_redis())

    try:
        if settings.grpc_enabled:
            from concurrent import futures

            import grpc

            from control_api.grpc_server import (
                ControlAgentServicer,
                _build_server_credentials,
                ensure_agent_report_token,
            )

            # Valida o token ANTES de criar qualquer task: startup falho não
            # deixa órfã a task do rule sync.
            ensure_agent_report_token(settings)
            if settings.notifications_api_url:
                ensure_notifications_configured(settings)
                notifier = NotificationsClient(
                    settings.notifications_api_url,
                    settings.notifications_service_token,
                    settings.notifications_timeout_seconds,
                )
                logger.info(
                    "notifications wiring enabled url=%s",
                    settings.notifications_api_url,
                )
            else:
                logger.info("notifications wiring disabled")
            servicer = ControlAgentServicer(
                session_factory=SessionLocal, notifier=notifier
            )
            grpc_server = grpc.server(
                futures.ThreadPoolExecutor(max_workers=4)
            )
            linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(
                servicer, grpc_server
            )
            bind = (
                f"[{settings.grpc_host}]:{settings.grpc_port}"
                if ":" in settings.grpc_host
                else f"{settings.grpc_host}:{settings.grpc_port}"
            )
            tls_paths = (
                settings.grpc_ca_cert_path,
                settings.grpc_cert_chain_path,
                settings.grpc_private_key_path,
            )
            if any(tls_paths):
                credentials = _build_server_credentials(*tls_paths)
                bound = grpc_server.add_secure_port(bind, credentials)
            else:
                if settings.environment == "production":
                    raise RuntimeError(
                        "mTLS é obrigatório em produção: configure "
                        "GRPC_CA_CERT_PATH, GRPC_CERT_CHAIN_PATH e "
                        "GRPC_PRIVATE_KEY_PATH."
                    )
                logger.warning(
                    "gRPC sem mTLS em %s; o AGENT_REPORT_TOKEN trafega em "
                    "texto claro. Configure os três caminhos GRPC_* para "
                    "exigir certificado de cliente.",
                    bind,
                )
                bound = grpc_server.add_insecure_port(bind)
            if bound == 0:
                raise RuntimeError(
                    f"Não foi possível fazer bind do servidor gRPC em "
                    f"{bind}; a porta está ocupada ou indisponível."
                )
            grpc_server.start()
            grpc_started = True

        if settings.rule_sync_worker_enabled:
            service = get_rule_sync_service()
            task = asyncio.create_task(service.run_forever(stop_event))

        if settings.downlink_worker_enabled:
            downlink_task = asyncio.create_task(
                DownlinkRetryWorker(
                    chirpstack_client=get_chirpstack_client()
                ).run_forever(stop_event)
            )

        if (
            settings.tenant_health_monitor_enabled
            and settings.mosquitto_admin_host
        ):
            publisher = PahoContainerDownPublisher(
                host=settings.mosquitto_admin_host,
                port=settings.mosquitto_admin_port,
                username=settings.mosquitto_admin_username,
                password=settings.mosquitto_admin_password,
                use_tls=settings.mosquitto_admin_use_tls,
                ca_cert=settings.mosquitto_admin_ca_cert,
                timeout=settings.mosquitto_admin_timeout_seconds,
            )
            monitor = ContainerDownMonitor(
                session_factory=SessionLocal,
                publisher=publisher,
                threshold_seconds=(
                    settings.tenant_health_monitor_down_threshold_seconds
                ),
                timeout_seconds=(
                    settings.tenant_health_monitor_timeout_seconds
                ),
                interval_seconds=(
                    settings.tenant_health_monitor_interval_seconds
                ),
                host=settings.tenant_health_monitor_host,
            )
            monitor_task = asyncio.create_task(monitor.run_forever(stop_event))
            logger.info("tenant health monitor enabled")
        else:
            logger.warning(
                "tenant health monitor disabled enabled=%s "
                "mqtt_admin_configured=%s",
                settings.tenant_health_monitor_enabled,
                bool(settings.mosquitto_admin_host),
            )

        if settings.observability_queue_sampling_enabled:
            collector = QueueMetricsCollector(
                session_factory=SessionLocal,
                rabbitmq=get_rabbitmq_client(),
                interval_seconds=(
                    settings.observability_queue_sampling_interval_seconds
                ),
            )
            queue_sampling_task = asyncio.create_task(
                collector.run_forever(stop_event)
            )
            logger.info(
                "queue metrics sampling enabled interval=%s",
                settings.observability_queue_sampling_interval_seconds,
            )
        else:
            logger.info("queue metrics sampling disabled")

        yield
    finally:
        try:
            if grpc_started:
                assert grpc_server is not None
                # Para de aceitar novas chamadas antes de encerrar o worker.
                await asyncio.to_thread(grpc_server.stop(5.0).wait)
            stop_event.set()
            if task is not None:
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except TimeoutError:
                    task.cancel()
            if downlink_task is not None:
                try:
                    await asyncio.wait_for(
                        downlink_task,
                        timeout=DOWNLINK_WORKER_SHUTDOWN_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    downlink_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await downlink_task
            if monitor_task is not None:
                try:
                    await asyncio.wait_for(
                        monitor_task,
                        timeout=5.0,
                    )
                except TimeoutError:
                    monitor_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await monitor_task
            if queue_sampling_task is not None:
                try:
                    await asyncio.wait_for(
                        queue_sampling_task,
                        timeout=5.0,
                    )
                except TimeoutError:
                    queue_sampling_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await queue_sampling_task
        finally:
            if notifier is not None:
                notifier.close()
            close_canonical_publisher()
            close_chirpstack_client()


def create_app() -> FastAPI:
    configure_logging("control-api", fallback_to_text=True)
    expose_docs = settings.environment != "production"
    application = FastAPI(
        title="LINX Control Plane API",
        lifespan=lifespan,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    install_request_id_middleware(application)
    application.add_exception_handler(
        QuotaError,
        quota_exception_handler,  # type: ignore[arg-type]
    )
    application.add_exception_handler(
        FeatureDisabledError,
        feature_disabled_exception_handler,  # type: ignore[arg-type]
    )
    application.add_exception_handler(
        PlanLimitError,
        plan_limit_exception_handler,  # type: ignore[arg-type]
    )

    @application.get("/health")
    def health(response: Response, db: Session = Depends(get_db)) -> dict:
        try:
            db.execute(text("SELECT 1"))
            db_ok = True
        except SQLAlchemyError:
            db_ok = False

        exhausted_deletions = 0
        if db_ok:
            try:
                exhausted_deletions = (
                    db.scalar(
                        select(func.count())
                        .select_from(RuleDeletion)
                        .where(
                            RuleDeletion.attempts
                            >= settings.rule_sync_max_attempts
                        )
                    )
                    or 0
                )
            except SQLAlchemyError:
                exhausted_deletions = 0

        if not db_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return {
            "status": "ok" if db_ok else "degraded",
            "db": db_ok,
            "rule_deletions_exhausted": exhausted_deletions,
        }

    application.include_router(
        rules_router,
        dependencies=[Depends(require_access_token)],
    )
    application.include_router(device_profile_router)
    application.include_router(sensor_types_router)
    application.include_router(devices_router)
    application.include_router(downlinks_router)
    application.include_router(application_router)
    application.include_router(api_credentials_router)
    application.include_router(application_status_router)
    application.include_router(audit_router)
    application.include_router(alerts_router)
    application.include_router(jobs_router)
    application.include_router(tenant_router)
    application.include_router(membership_router)
    application.include_router(network_connections_router)
    application.include_router(notification_contacts_router)
    application.include_router(internal_credentials_router)
    application.include_router(internal_router)
    application.include_router(ingest_router)
    application.include_router(external_router)
    application.include_router(webhooks_router)
    application.include_router(webhooks_jwt_router)
    application.include_router(board_integrations_router)
    application.include_router(credential_rotations_router)
    application.include_router(onboarding_router)
    application.include_router(observability_router)
    application.include_router(usage_router)
    application.include_router(usage_internal_router)
    application.include_router(gateways_router)

    return application


app = create_app()
