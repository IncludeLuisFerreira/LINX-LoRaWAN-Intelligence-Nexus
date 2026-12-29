"""Testes de retenção, compressão, plano e purge de webhooks (#449)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx
import pytest
from linx_shared.retention_plan import (
    DEFAULT_PLAN_POLICY,
    PLAN_POLICIES,
    normalize_plan,
)

from telemetry_edge.config import ConsumerSettings
from telemetry_edge.retention import (
    LOCK_NAMESPACE,
    RetentionPlanSync,
    RetentionWorker,
    purge_expired_webhook_deliveries,
)
from telemetry_edge.schema import (
    DEFAULT_COMPRESSION_DAYS,
    DEFAULT_RETENTION_DAYS,
    ensure_retention_policy,
    ensure_webhook_schema,
)

ROOT = Path(__file__).resolve().parents[4]


def _candidate_urls() -> list[str]:
    urls: list[str] = []
    for var in (
        "TELEMETRY_TEST_DATABASE_URL",
        "TELEMETRY_STORE_URL",
        "DATABASE_URL",
    ):
        raw = (os.getenv(var) or "").strip()
        if raw:
            urls.append(raw)
    urls.extend(
        [
            "postgresql://linx:ci-db-pass@localhost:55432/linx",
            "postgresql://linx:ci-db-pass@localhost:5432/linx",
        ]
    )
    return urls


async def _connect_admin():
    for url in _candidate_urls():
        try:
            conn = await asyncpg.connect(url, timeout=3)
        except Exception:
            continue
        has_ts = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_extension "
            "WHERE extname = 'timescaledb')"
        )
        if not has_ts:
            try:
                await conn.execute("CREATE EXTENSION timescaledb")
            except Exception:
                await conn.close()
                continue
        return url, conn
    return None, None


async def _new_schema(dsn: str, schema: str) -> asyncpg.Connection:
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
    finally:
        await admin.close()
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'SET search_path TO "{schema}", public')
    await conn.execute("""
        CREATE TABLE telemetry (
            time TIMESTAMPTZ NOT NULL,
            dev_eui TEXT NOT NULL,
            payload JSONB NOT NULL,
            rssi INT,
            snr FLOAT,
            app_id TEXT,
            event_type TEXT NOT NULL
        )
        """)
    await conn.execute(
        "SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE)"
    )
    await ensure_webhook_schema(dsn, schema=schema, connection=conn)
    return conn


async def _drop_schema(dsn: str, schema: str) -> None:
    admin = await asyncpg.connect(dsn)
    try:
        for proc, func in (
            ("policy_compression", "remove_compression_policy"),
            ("policy_retention", "remove_retention_policy"),
        ):
            rows = await admin.fetch(
                """
                SELECT job_id FROM timescaledb_information.jobs
                WHERE proc_name = $1 AND hypertable_schema = $2
                """,
                proc,
                schema,
            )
            if rows:
                try:
                    await admin.execute(
                        f"SELECT {func}($1::regclass)",
                        f'"{schema}".telemetry',
                    )
                except Exception:
                    pass
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    finally:
        await admin.close()


@pytest.fixture
async def tsdb():
    dsn, admin = await _connect_admin()
    if admin is None:
        pytest.skip("TimescaleDB indisponível para testes de retenção")
    await admin.close()
    schema = f"ret_{uuid4().hex[:10]}"
    conn = await _new_schema(dsn, schema)
    try:
        yield dsn, schema, conn
    finally:
        await conn.close()
        await _drop_schema(dsn, schema)


def _settings(**overrides) -> ConsumerSettings:
    params = dict(
        _env_file=None,
        app_id="app-a",
        db_password="tenant-pass",
        app_service_token="x" * 40,
        control_api_url="http://control.test",
        retention_policy_sync_enabled=False,
        retention_default_telemetry_days=30,
        retention_default_compression_days=7,
        retention_default_webhook_delivery_days=30,
        webhook_purge_interval_seconds=3600.0,
        webhook_purge_batch_size=2,
    )
    params.update(overrides)
    return ConsumerSettings(**params)  # type: ignore[arg-type]


def _transport(handler):
    return httpx.MockTransport(handler)


async def _policy_jobs(conn, schema: str) -> dict[str, dict]:
    rows = await conn.fetch(
        """
        SELECT job_id, proc_name, config
        FROM timescaledb_information.jobs
        WHERE hypertable_schema = $1
          AND hypertable_name = 'telemetry'
          AND proc_name IN ('policy_compression', 'policy_retention')
        ORDER BY proc_name
        """,
        schema,
    )
    jobs = {}
    for row in rows:
        item = dict(row)
        if isinstance(item.get("config"), str):
            item["config"] = json.loads(item["config"])
        jobs[row["proc_name"]] = item
    return jobs


async def _insert_delivery(
    conn,
    schema: str,
    *,
    status: str,
    created_days_ago: int,
    next_attempt_at: datetime | None = None,
) -> int:
    created = datetime.now(timezone.utc) - timedelta(days=created_days_ago)
    return await conn.fetchval(
        f"""
        INSERT INTO "{schema}".webhook_deliveries
            (webhook_id, application_id, event_id, event_type, status,
             created_at, next_attempt_at)
        VALUES ($1, $2, $3, 'up', $4, $5, $6)
        RETURNING id
        """,
        uuid4(),
        uuid4(),
        uuid4(),
        status,
        created,
        next_attempt_at,
    )


def test_schema_sql_and_python_defaults_are_in_sync():
    sql = (ROOT / "client" / "db" / "schema.sql").read_text(encoding="utf-8")
    normalized = " ".join(sql.split()).lower()
    assert "timescaledb.compress" in normalized
    assert "timescaledb.compress_segmentby = 'app_id,dev_eui'" in normalized
    assert "timescaledb.compress_orderby = 'time desc'" in normalized
    assert "add_compression_policy(" in normalized
    assert "add_retention_policy(" in normalized
    assert f"interval '{DEFAULT_COMPRESSION_DAYS} days'" in normalized
    assert f"interval '{DEFAULT_RETENTION_DAYS} days'" in normalized
    assert (
        DEFAULT_RETENTION_DAYS == DEFAULT_PLAN_POLICY.telemetry_retention_days
    )
    assert (
        DEFAULT_COMPRESSION_DAYS
        == DEFAULT_PLAN_POLICY.telemetry_compression_days
    )
    assert normalize_plan("PRO") == "pro"
    assert normalize_plan("enterprise") is None
    assert set(PLAN_POLICIES) == {"free", "standard", "pro"}


async def test_schema_sql_fresh_volume_creates_same_policies():
    dsn, admin = await _connect_admin()
    if admin is None:
        pytest.skip("TimescaleDB indisponível para testes de retenção")
    await admin.close()
    schema = f"fresh_{uuid4().hex[:10]}"
    admin = await asyncpg.connect(dsn)
    conn = await asyncpg.connect(dsn)
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        await conn.execute(f'SET search_path TO "{schema}", public')
        sql = (ROOT / "client" / "db" / "schema.sql").read_text(
            encoding="utf-8"
        )
        await conn.execute(sql)
        jobs = await _policy_jobs(conn, schema)
        assert (
            jobs["policy_compression"]["config"]["compress_after"]
            == f"{DEFAULT_COMPRESSION_DAYS} days"
        )
        assert jobs["policy_retention"]["config"]["drop_after"] == (
            f"{DEFAULT_RETENTION_DAYS} days"
        )
        # Reexecutar o script é idempotente e não duplica policies.
        await conn.execute(sql)
        assert len(await _policy_jobs(conn, schema)) == 2
        tables = {
            row["tablename"]
            for row in await conn.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname = $1",
                schema,
            )
        }
        assert {"telemetry", "webhook_deliveries"} <= tables
    finally:
        await conn.close()
        await admin.close()
        await _drop_schema(dsn, schema)


async def test_ensure_retention_policy_is_idempotent_and_alters_job(tsdb):
    _, schema, conn = tsdb
    comp1, ret1 = await ensure_retention_policy(
        conn, schema=schema, retention_days=30, compression_days=7
    )
    comp2, ret2 = await ensure_retention_policy(
        conn, schema=schema, retention_days=30, compression_days=7
    )
    assert (comp1, ret1) == (comp2, ret2)
    jobs = await _policy_jobs(conn, schema)
    assert len(jobs) == 2
    assert jobs["policy_compression"]["config"]["compress_after"] == "7 days"
    assert jobs["policy_retention"]["config"]["drop_after"] == "30 days"

    comp3, ret3 = await ensure_retention_policy(
        conn, schema=schema, retention_days=90, compression_days=14
    )
    assert (comp3, ret3) == (comp1, ret1)
    jobs = await _policy_jobs(conn, schema)
    assert len(jobs) == 2
    assert jobs["policy_compression"]["config"]["compress_after"] == "14 days"
    assert jobs["policy_retention"]["config"]["drop_after"] == "90 days"
    enabled = await conn.fetchval(
        """
        SELECT compression_enabled
        FROM timescaledb_information.hypertables
        WHERE hypertable_schema = $1 AND hypertable_name = 'telemetry'
        """,
        schema,
    )
    assert enabled is True


async def test_plan_sync_tag_changes_alter_job_and_fallback(tsdb):
    dsn, schema, conn = tsdb
    responses: list[tuple[int, dict]] = []
    seen_headers: list[dict[str, str]] = []
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        seen_paths.append(request.url.path)
        status, payload = responses.pop(0)
        return httpx.Response(status, json=payload)

    settings = _settings(
        retention_policy_sync_enabled=True,
        tenant_plan="free",
        retention_default_telemetry_days=45,
        retention_default_compression_days=10,
        retention_default_webhook_delivery_days=12,
    )
    http_client = httpx.AsyncClient(transport=_transport(handler))
    plan_sync = RetentionPlanSync(settings, client=http_client)
    worker = RetentionWorker(settings, dsn, schema=schema, plan_sync=plan_sync)

    # tag known -> sync -> alter_job
    responses.append((200, {"plan": "pro"}))
    assert await plan_sync.refresh(force=True) is True
    assert plan_sync.plan == "pro"
    await worker.run_once(purge=False)
    jobs = await _policy_jobs(conn, schema)
    assert jobs["policy_compression"]["config"]["compress_after"] == (
        "30 days"
    )
    assert jobs["policy_retention"]["config"]["drop_after"] == "365 days"
    assert seen_paths[-1] == (
        "/internal/v1/applications/app-a/retention-policy"
    )
    assert seen_headers[-1]["x-linx-app-id"] == "app-a"
    assert seen_headers[-1]["x-edge-service-token"] == "x" * 40

    # tag removed -> null -> fallback env conservative
    responses.append((200, {"plan": None}))
    assert await plan_sync.refresh(force=True) is True
    assert plan_sync.plan is None
    await worker.run_once(purge=False)
    jobs = await _policy_jobs(conn, schema)
    assert jobs["policy_compression"]["config"]["compress_after"] == (
        "10 days"
    )
    assert jobs["policy_retention"]["config"]["drop_after"] == "45 days"

    # tag unknown -> fallback (not accepted as plan)
    responses.append((200, {"plan": "enterprise"}))
    await plan_sync.refresh(force=True)
    assert plan_sync.plan is None
    await worker.run_once(purge=False)
    jobs = await _policy_jobs(conn, schema)
    assert jobs["policy_retention"]["config"]["drop_after"] == "45 days"

    # sync error after a valid plan keeps the last applied plan
    responses.append((200, {"plan": "standard"}))
    await plan_sync.refresh(force=True)
    assert plan_sync.plan == "standard"
    responses.append((500, {"detail": "boom"}))
    assert await plan_sync.refresh(force=True) is False
    assert plan_sync.plan == "standard"
    await worker.run_once(purge=False)
    jobs = await _policy_jobs(conn, schema)
    assert jobs["policy_retention"]["config"]["drop_after"] == "90 days"
    await http_client.aclose()


async def test_sync_never_accepts_unknown_initial_env_plan():
    settings = _settings(tenant_plan="bogus")
    plan_sync = RetentionPlanSync(settings)
    assert plan_sync.plan is None
    assert plan_sync.effective_policy().telemetry_retention_days == 30


async def test_purge_preserves_non_terminal_and_future_retry(tsdb):
    dsn, schema, conn = tsdb
    future = datetime.now(timezone.utc) + timedelta(days=2)
    past = datetime.now(timezone.utc) - timedelta(days=1)
    old_success = await _insert_delivery(
        conn, schema, status="success", created_days_ago=40
    )
    old_dead = await _insert_delivery(
        conn, schema, status="dead", created_days_ago=40
    )
    old_dead_retried = await _insert_delivery(
        conn,
        schema,
        status="dead",
        created_days_ago=40,
        next_attempt_at=past,
    )
    keep_success_future = await _insert_delivery(
        conn,
        schema,
        status="success",
        created_days_ago=40,
        next_attempt_at=future,
    )
    keep_pending = await _insert_delivery(
        conn, schema, status="pending", created_days_ago=40
    )
    keep_failed = await _insert_delivery(
        conn,
        schema,
        status="failed",
        created_days_ago=40,
        next_attempt_at=past,
    )
    keep_recent = await _insert_delivery(
        conn, schema, status="success", created_days_ago=1
    )

    settings = _settings(webhook_purge_batch_size=1)
    plan_sync = RetentionPlanSync(settings)
    worker = RetentionWorker(settings, dsn, schema=schema, plan_sync=plan_sync)

    removed_first = await worker.run_once()
    removed_second = await worker.run_once()
    assert removed_first == 3
    assert removed_second == 0

    rows = await conn.fetch(
        f'SELECT id, status FROM "{schema}".webhook_deliveries'
    )
    remaining = {row["id"] for row in rows}
    assert old_success not in remaining
    assert old_dead not in remaining
    assert old_dead_retried not in remaining
    assert keep_success_future in remaining
    assert keep_pending in remaining
    assert keep_failed in remaining
    assert keep_recent in remaining


async def test_purge_direct_helper_batches(tsdb):
    _, schema, conn = tsdb
    ids = [
        await _insert_delivery(
            conn, schema, status="success", created_days_ago=40
        )
        for _ in range(5)
    ]
    deleted = await purge_expired_webhook_deliveries(
        conn, schema=schema, retention_days=30, batch_size=2
    )
    assert deleted == 5
    assert (
        await conn.fetchval(
            f'SELECT count(*) FROM "{schema}".webhook_deliveries'
        )
        == 0
    )
    assert ids


async def test_advisory_lock_blocks_concurrent_worker_and_is_released(tsdb):
    dsn, schema, conn = tsdb
    old_id = await _insert_delivery(
        conn, schema, status="success", created_days_ago=40
    )
    settings = _settings()
    worker = RetentionWorker(
        settings, dsn, schema=schema, plan_sync=RetentionPlanSync(settings)
    )
    locker = await asyncpg.connect(dsn)
    try:
        acquired = await locker.fetchval(
            """
            SELECT pg_try_advisory_lock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
        assert acquired is True
        # Segundo worker não executa o ciclo enquanto o lock está tomado.
        assert await worker.run_once() == 0
        assert (
            await conn.fetchval(
                f'SELECT count(*) FROM "{schema}".webhook_deliveries'
            )
            == 1
        )

        await locker.execute(
            """
            SELECT pg_advisory_unlock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
        assert await worker.run_once() == 1
        # Worker liberou no finally: lock pode ser readquirido.
        assert (
            await locker.fetchval(
                """
                SELECT pg_try_advisory_lock(
                    hashtext(current_database() || ':' || $1)
                )
                """,
                LOCK_NAMESPACE,
            )
            is True
        )
        await locker.execute(
            """
            SELECT pg_advisory_unlock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
    finally:
        await locker.close()
    assert old_id


async def test_advisory_lock_released_on_cycle_error(tsdb):
    dsn, schema, _ = tsdb
    settings = _settings()
    worker = RetentionWorker(
        settings, dsn, schema=schema, plan_sync=RetentionPlanSync(settings)
    )
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            f'ALTER TABLE "{schema}".telemetry RENAME TO telemetry_broken'
        )
    finally:
        await conn.close()

    with pytest.raises(asyncpg.PostgresError):
        await worker.run_once()

    locker = await asyncpg.connect(dsn)
    try:
        acquired = await locker.fetchval(
            """
            SELECT pg_try_advisory_lock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
        assert acquired is True
        await locker.execute(
            """
            SELECT pg_advisory_unlock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
    finally:
        await locker.close()


async def test_worker_lifecycle_start_purge_and_cancel(tsdb):
    dsn, schema, conn = tsdb
    await _insert_delivery(conn, schema, status="dead", created_days_ago=40)
    settings = _settings(
        webhook_purge_interval_seconds=0.05,
        retention_policy_sync_interval_seconds=0.05,
        retention_policy_sync_enabled=False,
    )
    worker = RetentionWorker(
        settings,
        dsn,
        schema=schema,
        plan_sync=RetentionPlanSync(settings),
        interval_seconds=0.05,
    )
    task = asyncio.create_task(worker.run())
    try:
        for _ in range(100):
            count = await conn.fetchval(
                f'SELECT count(*) FROM "{schema}".webhook_deliveries'
            )
            if count == 0:
                break
            await asyncio.sleep(0.02)
        assert count == 0
    finally:
        task.cancel()
        result = await asyncio.gather(task, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError)
    assert task.done()

    locker = await asyncpg.connect(dsn)
    try:
        acquired = await locker.fetchval(
            """
            SELECT pg_try_advisory_lock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
        assert acquired is True
        await locker.execute(
            """
            SELECT pg_advisory_unlock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
    finally:
        await locker.close()


async def test_purge_works_with_compressed_telemetry_chunk(tsdb):
    dsn, schema, conn = tsdb
    old_ts = datetime.now(timezone.utc) - timedelta(days=10)
    await conn.execute(
        """
        INSERT INTO telemetry
            (time, dev_eui, payload, app_id, event_type)
        VALUES ($1, 'dev-1', '{}'::jsonb, 'app-a', 'up')
        """,
        old_ts,
    )
    settings = _settings()
    plan_sync = RetentionPlanSync(settings)
    worker = RetentionWorker(settings, dsn, schema=schema, plan_sync=plan_sync)
    # Aplica compressão (default 7 dias) e comprime manualmente o chunk.
    await worker.run_once(purge=False)
    chunks = await conn.fetch(
        """
        SELECT format('%I.%I', chunk_schema, chunk_name) AS name
        FROM timescaledb_information.chunks
        WHERE hypertable_schema = $1
          AND hypertable_name = 'telemetry'
          AND NOT is_compressed
        """,
        schema,
    )
    assert chunks
    await conn.execute(f'SET search_path TO "{schema}", public')
    for chunk in chunks:
        await conn.execute(
            "SELECT compress_chunk($1::regclass)", chunk["name"]
        )
    compressed = await conn.fetchval(
        """
        SELECT count(*)
        FROM timescaledb_information.chunks
        WHERE hypertable_schema = $1
          AND hypertable_name = 'telemetry'
          AND is_compressed
        """,
        schema,
    )
    assert compressed >= 1

    old_id = await _insert_delivery(
        conn, schema, status="success", created_days_ago=40
    )
    assert await worker.run_once() == 1
    remaining = await conn.fetchval(
        f"""
        SELECT count(*) FROM "{schema}".webhook_deliveries WHERE id = $1
        """,
        old_id,
    )
    assert remaining == 0
    # Retention/compressão e purge são independentes: chunk segue comprimido.
    assert (
        await conn.fetchval(
            """
            SELECT count(*) FROM timescaledb_information.chunks
            WHERE hypertable_schema = $1
              AND hypertable_name = 'telemetry'
              AND is_compressed
            """,
            schema,
        )
        >= 1
    )


def test_apply_retention_policy_script_resolves_plan():
    script_path = ROOT / "scripts" / "apply_retention_policy.py"
    spec = importlib.util.spec_from_file_location(
        "apply_retention_policy", script_path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    days, comp, normalized = module.resolve_policy("standard")
    assert (days, comp, normalized) == (90, 14, "standard")
    days, comp, normalized = module.resolve_policy("bogus")
    assert (days, comp, normalized) == (30, 7, None)
    days, comp, normalized = module.resolve_policy(
        None, retention_days=100, compression_days=20
    )
    assert (days, comp, normalized) == (100, 20, None)


async def test_apply_retention_policy_script_updates_db(tsdb):
    dsn, schema, conn = tsdb
    script_path = ROOT / "scripts" / "apply_retention_policy.py"
    completed = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            str(script_path),
            "--dsn",
            dsn,
            "--schema",
            schema,
            "--plan",
            "pro",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    jobs = await _policy_jobs(conn, schema)
    assert jobs["policy_retention"]["config"]["drop_after"] == "365 days"
    assert jobs["policy_compression"]["config"]["compress_after"] == "30 days"
    # Repetir é idempotente (não duplica jobs).
    completed = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            str(script_path),
            "--dsn",
            dsn,
            "--schema",
            schema,
            "--plan",
            "pro",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert len(await _policy_jobs(conn, schema)) == 2
