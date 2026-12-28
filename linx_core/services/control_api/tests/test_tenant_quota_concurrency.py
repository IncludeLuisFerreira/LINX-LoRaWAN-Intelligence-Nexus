"""Prova de concorrência: só ``limit`` criações passam sob lock do tenant."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import QUOTA_APPLICATIONS, TenantQuota
from sqlalchemy.orm import Session

from control_api.services.quota import QuotaError, enforce_tenant_quota


@pytest.fixture
def isolated_db():
    """Schema Postgres descartável com engine próprio para sessões."""
    import linx_shared.models  # noqa: F401
    from linx_shared.core.config import settings as shared_settings
    from linx_shared.db.base_class import Base

    schema = f"quota_conc_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(shared_settings.database_url)
    with admin.begin() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))

    separator = "&" if "?" in shared_settings.database_url else "?"
    schema_url = (
        f"{shared_settings.database_url}{separator}"
        f"options=-csearch_path={schema}"
    )
    engine = sa.create_engine(schema_url, pool_size=8, max_overflow=8)
    Base.metadata.create_all(engine)
    try:
        yield SimpleNamespace(engine=engine, schema=schema)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_concurrent_application_creations_only_limit_pass(isolated_db):
    engine = isolated_db.engine
    tenant_id = uuid.uuid4()
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Concurrent"))
        session.add(
            TenantQuota(
                tenant_id=tenant_id,
                resource=QUOTA_APPLICATIONS,
                limit=2,
            )
        )
        session.commit()

    barrier = threading.Barrier(6)

    def attempt(index: int) -> int:
        with Session(engine) as session:
            try:
                barrier.wait(timeout=10)
                enforce_tenant_quota(session, tenant_id, QUOTA_APPLICATIONS)
                session.add(
                    Application(
                        tenant_id=tenant_id,
                        name=f"App-{index}",
                    )
                )
                session.commit()
                return 201
            except QuotaError as exc:
                session.rollback()
                return exc.status_code
            except Exception:
                session.rollback()
                raise

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(attempt, range(6)))

    assert results.count(201) == 2
    assert results.count(429) == 4
    with Session(engine) as session:
        count = session.scalar(
            sa.select(sa.func.count())
            .select_from(Application)
            .where(Application.tenant_id == tenant_id)
        )
    assert count == 2
