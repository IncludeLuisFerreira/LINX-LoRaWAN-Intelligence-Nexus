import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Response, status
from linx_shared.db.base import get_db
from linx_shared.grpc import linx_agent_pb2_grpc
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.config import settings
from control_api.dependencies import get_rule_sync_service
from control_api.routes.rules import router as rules_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    grpc_server = None
    if settings.grpc_enabled:
        from concurrent import futures

        import grpc
        from linx_shared.db.base import SessionLocal

        from control_api.grpc_server import (
            ControlAgentServicer,
            _build_server_credentials,
            ensure_agent_report_token,
        )

        # Valida o token ANTES de criar qualquer task: startup falho não
        # deixa órfã a task do rule sync.
        ensure_agent_report_token(settings)
        servicer = ControlAgentServicer(session_factory=SessionLocal)
        grpc_server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(
            servicer, grpc_server
        )
        bind = (
            f"[{settings.grpc_host}]:{settings.grpc_port}"
            if ":" in settings.grpc_host
            else f"{settings.grpc_host}:{settings.grpc_port}"
        )
        if (
            settings.grpc_ca_cert_path
            or settings.grpc_cert_chain_path
            or settings.grpc_private_key_path
        ):
            credentials = _build_server_credentials(
                settings.grpc_ca_cert_path,
                settings.grpc_cert_chain_path,
                settings.grpc_private_key_path,
            )
            bound = grpc_server.add_secure_port(bind, credentials)
        else:
            bound = grpc_server.add_insecure_port(bind)
        if bound == 0:
            raise RuntimeError(
                f"Não foi possível fazer bind do servidor gRPC em {bind}; "
                "a porta está ocupada ou indisponível."
            )
        grpc_server.start()

    stop_event = asyncio.Event()
    task = None
    if settings.rule_sync_worker_enabled:
        service = get_rule_sync_service()
        task = asyncio.create_task(service.run_forever(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        if task is not None:
            await task
        if grpc_server is not None:
            # Grace period: RPCs em voo terminam antes do shutdown.
            grpc_server.stop(grace=5.0).wait()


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

    @application.get("/health")
    def health(response: Response, db: Session = Depends(get_db)) -> dict:
        try:
            db.execute(text("SELECT 1"))
            db_ok = True
        except SQLAlchemyError:
            db_ok = False

        if not db_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return {
            "status": "ok" if db_ok else "degraded",
            "db": db_ok,
        }

    application.include_router(
        rules_router,
        dependencies=[Depends(require_access_token)],
    )

    return application


app = create_app()
