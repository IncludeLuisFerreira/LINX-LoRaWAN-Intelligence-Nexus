from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from linx_shared.core.config import settings
from linx_shared.db.base_class import Base
from linx_shared.models.api_credential import ApiCredential  # noqa: F401
from linx_shared.models.api_request_log import ApiRequestLog  # noqa: F401
from linx_shared.models.application import Application  # noqa: F401
from linx_shared.models.board_integration import (  # noqa: F401
    BoardIntegration,
)
from linx_shared.models.device import Device  # noqa: F401
from linx_shared.models.job import Job  # noqa: F401
from linx_shared.models.job_outbox import JobOutbox  # noqa: F401
from linx_shared.models.network_connection import (  # noqa: F401
    NetworkConnection,
)
from linx_shared.models.tenant import Tenant  # noqa: F401
from linx_shared.models.tenant_quota import TenantQuota  # noqa: F401
from linx_shared.models.tenant_user import TenantUser  # noqa: F401
from linx_shared.models.usage import UsageDaily, UsageEvent  # noqa: F401
from linx_shared.models.user import User  # noqa: F401
from linx_shared.models.webhook_delivery import WebhookDelivery  # noqa: F401
from linx_shared.models.webhook_endpoint import WebhookEndpoint  # noqa: F401

engine = create_engine(
    settings.database_url,
    connect_args={
        "connect_timeout": settings.db_connect_timeout,
        "options": f"-c lock_timeout={settings.db_lock_timeout_ms}",
    },
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine)

__all__ = ["Base", "engine", "SessionLocal"]


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
