"""Testes das rotas administrativas de webhook no edge do tenant."""

from __future__ import annotations

import asyncio
import os
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.security.egress import (
    resolve_outbound_target_async as real_resolve_outbound_target_async,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from telemetry_edge import webhook_admin as webhook_admin_module
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.main import create_app
from telemetry_edge.webhook_admin import SqlAlchemyWebhookAdminRepository
from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
)
from telemetry_edge.webhook_dispatch import (
    WebhookDeliveryModel,
    WebhookDispatcher,
    WebhookEndpointModel,
    _async_database_url,
)
from tests.tokens import token_for

BASE_URL = "http://tenant-edge.test"


def _addrinfo(*addresses: str):
    return [
        (
            socket.AF_INET6 if ":" in address else socket.AF_INET,
            0,
            0,
            "",
            (address, 443),
        )
        for address in addresses
    ]


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    async def fake_resolve(url: str):
        return await real_resolve_outbound_target_async(
            url,
            resolver=lambda *_args: _addrinfo("93.184.216.34"),
        )

    monkeypatch.setattr(
        webhook_admin_module, "resolve_outbound_target_async", fake_resolve
    )


class FakeAdminRepository:
    """Repositório local em memória com o mesmo recorte por aplicação."""

    def __init__(self) -> None:
        self.endpoints: dict[UUID, WebhookEndpoint] = {}
        self.deliveries: list[DeliveryRecord] = []
        self.create_calls: list[dict] = []

    async def create_endpoint(
        self,
        *,
        application_id: UUID,
        url: str,
        secret: bytes,
        events: list[str],
        enabled: bool,
    ) -> WebhookEndpoint:
        now = datetime.now(timezone.utc)
        endpoint = WebhookEndpoint(
            id=uuid4(),
            application_id=application_id,
            credential_id=None,
            url=url,
            secret=secret,
            events=list(events),
            enabled=enabled,
            created_at=now,
            updated_at=now,
        )
        self.endpoints[endpoint.id] = endpoint
        self.create_calls.append(
            {
                "application_id": application_id,
                "url": url,
                "secret": secret,
                "events": list(events),
                "enabled": enabled,
            }
        )
        return endpoint

    async def list_enabled(
        self, application_id: UUID
    ) -> list[WebhookEndpoint]:
        return [
            endpoint
            for endpoint in self.endpoints.values()
            if endpoint.application_id == application_id and endpoint.enabled
        ]

    async def list_endpoints(
        self, application_id: UUID, *, skip: int, limit: int
    ) -> list[WebhookEndpoint]:
        items = [
            endpoint
            for endpoint in self.endpoints.values()
            if endpoint.application_id == application_id
        ]
        items.sort(key=lambda endpoint: (endpoint.created_at, endpoint.id))
        end = skip + limit
        return items[skip:end]

    async def get_endpoint(
        self, application_id: UUID, webhook_id: UUID
    ) -> WebhookEndpoint | None:
        endpoint = self.endpoints.get(webhook_id)
        if endpoint is None or endpoint.application_id != application_id:
            return None
        return endpoint

    async def update_endpoint(
        self,
        application_id: UUID,
        webhook_id: UUID,
        changes: dict,
    ) -> WebhookEndpoint | None:
        endpoint = await self.get_endpoint(application_id, webhook_id)
        if endpoint is None:
            return None
        for key, value in changes.items():
            setattr(endpoint, key, value)
        endpoint.updated_at = datetime.now(timezone.utc)
        return endpoint

    async def delete_endpoint(
        self, application_id: UUID, webhook_id: UUID
    ) -> bool:
        endpoint = await self.get_endpoint(application_id, webhook_id)
        if endpoint is None:
            return False
        self.endpoints.pop(webhook_id)
        return True

    async def list_deliveries(
        self,
        application_id: UUID,
        webhook_id: UUID,
        *,
        skip: int,
        limit: int,
    ) -> list[DeliveryRecord]:
        items = [
            delivery
            for delivery in self.deliveries
            if delivery.webhook_id == webhook_id
            and delivery.application_id == application_id
        ]
        items.sort(
            key=lambda delivery: (delivery.created_at, delivery.id),
            reverse=True,
        )
        end = skip + limit
        return items[skip:end]


def _settings(app_id: UUID) -> ConsumerSettings:
    return ConsumerSettings(
        _env_file=None,  # type: ignore[call-arg]
        app_id=str(app_id),
        rabbit_url="amqp://tenant:secret@localhost:5672/%2f",
        db_password="tenant-db-pass",
        app_service_token=token_for(str(app_id)),
        control_api_url="http://control-api.test",
    )


def _headers(app_id: UUID) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": token_for(str(app_id)),
        "X-Linx-App-Id": str(app_id),
    }


@pytest.fixture
def context():
    app_id = uuid4()
    application = create_app(_settings(app_id), with_lifespan=False)
    repository = FakeAdminRepository()
    application.state.webhook_admin_repository = repository
    return app_id, application, repository


async def _client(application) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application),
        base_url=BASE_URL,
    )


async def test_create_list_patch_delete_local_crud(context):
    app_id, application, repository = context
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://example.test/hook", "events": ["up"]},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["application_id"] == str(app_id)
        assert body["url"] == "https://example.test/hook"
        assert body["events"] == ["up"]
        assert body["enabled"] is True
        assert isinstance(body["secret"], str) and body["secret"]
        stored = repository.endpoints[UUID(body["id"])]
        assert stored.secret == body["secret"].encode("utf-8")

        listed = await client.get(
            "/internal/v1/webhooks", headers=_headers(app_id)
        )
        assert listed.status_code == 200, listed.text
        items = listed.json()
        assert len(items) == 1
        assert "secret" not in items[0]

        patched = await client.patch(
            f"/internal/v1/webhooks/{body['id']}",
            headers=_headers(app_id),
            json={"url": "https://example.test/new", "enabled": False},
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["url"] == "https://example.test/new"
        assert updated["enabled"] is False
        assert updated["events"] == ["up"]
        assert "secret" not in updated
        assert repository.endpoints[UUID(body["id"])].secret == (
            body["secret"].encode("utf-8")
        )

        deleted = await client.delete(
            f"/internal/v1/webhooks/{body['id']}",
            headers=_headers(app_id),
        )
        assert deleted.status_code == 204, deleted.text
        assert repository.endpoints == {}

        again = await client.delete(
            f"/internal/v1/webhooks/{body['id']}",
            headers=_headers(app_id),
        )
        assert again.status_code == 404


async def test_list_only_returns_current_application(context):
    app_id, application, repository = context
    other_app_id = uuid4()
    other = await repository.create_endpoint(
        application_id=other_app_id,
        url="https://other.test/hook",
        secret=b"other-secret",
        events=["up"],
        enabled=True,
    )
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://example.test/hook"},
        )
        assert created.status_code == 201, created.text

        listed = await client.get(
            "/internal/v1/webhooks", headers=_headers(app_id)
        )

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [created.json()["id"]]
    assert str(other.id) not in {item["id"] for item in listed.json()}


async def test_other_app_webhook_is_404(context):
    app_id, application, repository = context
    other_app_id = uuid4()
    other = await repository.create_endpoint(
        application_id=other_app_id,
        url="https://other.test/hook",
        secret=b"other-secret",
        events=["up"],
        enabled=True,
    )
    async with await _client(application) as client:
        patched = await client.patch(
            f"/internal/v1/webhooks/{other.id}",
            headers=_headers(app_id),
            json={"enabled": False},
        )
        deleted = await client.delete(
            f"/internal/v1/webhooks/{other.id}",
            headers=_headers(app_id),
        )
        deliveries = await client.get(
            f"/internal/v1/webhooks/{other.id}/deliveries",
            headers=_headers(app_id),
        )

    assert patched.status_code == 404
    assert deleted.status_code == 404
    assert deliveries.status_code == 404
    assert other.id in repository.endpoints


async def test_header_app_mismatch_with_body_or_tenant_is_404(context):
    app_id, application, repository = context
    other_app_id = uuid4()
    async with await _client(application) as client:
        body_mismatch = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={
                "url": "https://example.test/hook",
                "application_id": str(other_app_id),
            },
        )
        header_mismatch = await client.get(
            "/internal/v1/webhooks",
            headers=_headers(other_app_id),
        )
        missing_header = await client.get(
            "/internal/v1/webhooks",
            headers={"X-Edge-Service-Token": token_for(str(app_id))},
        )

    assert body_mismatch.status_code == 404
    assert header_mismatch.status_code == 404
    assert missing_header.status_code == 401
    assert repository.create_calls == []


async def test_webhook_admin_rejects_private_http_url(context):
    app_id, application, repository = context
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "http://169.254.169.254/latest/meta-data"},
        )
        created_private = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://10.0.0.1/hook"},
        )
        patched = await client.patch(
            "/internal/v1/webhooks/00000000-0000-4000-8000-000000000001",
            headers=_headers(app_id),
            json={"url": "http://127.0.0.1/hook"},
        )

    assert created.status_code == 422
    assert created_private.status_code == 422
    assert patched.status_code == 422
    assert repository.create_calls == []


async def test_create_rejects_hostname_resolving_private(context, monkeypatch):
    app_id, application, repository = context

    async def private_resolve(url: str):
        return await real_resolve_outbound_target_async(
            url,
            resolver=lambda *_args: _addrinfo("127.0.0.1"),
        )

    monkeypatch.setattr(
        webhook_admin_module, "resolve_outbound_target_async", private_resolve
    )
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://rebind.example/hook"},
        )

    assert created.status_code == 422
    assert repository.create_calls == []


async def test_update_rejects_hostname_resolving_private(context, monkeypatch):
    app_id, application, repository = context
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://example.test/hook"},
        )
        assert created.status_code == 201, created.text

        async def private_resolve(url: str):
            return await real_resolve_outbound_target_async(
                url,
                resolver=lambda *_args: _addrinfo("10.0.0.5"),
            )

        monkeypatch.setattr(
            webhook_admin_module,
            "resolve_outbound_target_async",
            private_resolve,
        )
        patched = await client.patch(
            f"/internal/v1/webhooks/{created.json()['id']}",
            headers=_headers(app_id),
            json={"url": "https://rebind.example/new"},
        )

    assert patched.status_code == 422
    stored = repository.endpoints[UUID(created.json()["id"])]
    assert stored.url == "https://example.test/hook"


async def test_missing_or_invalid_service_token_is_401(context):
    app_id, application, _repository = context
    async with await _client(application) as client:
        missing = await client.get(
            "/internal/v1/webhooks",
            headers={"X-Linx-App-Id": str(app_id)},
        )
        wrong = await client.get(
            "/internal/v1/webhooks",
            headers={
                "X-Edge-Service-Token": "wrong-token",
                "X-Linx-App-Id": str(app_id),
            },
        )
        other_app = await client.get(
            "/internal/v1/webhooks",
            headers={
                "X-Edge-Service-Token": token_for(str(uuid4())),
                "X-Linx-App-Id": str(app_id),
            },
        )

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert other_app.status_code == 401


async def test_deliveries_are_isolated_by_application(context):
    app_id, application, repository = context
    other_app_id = uuid4()
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://example.test/hook"},
        )
    webhook_id = UUID(created.json()["id"])
    other = await repository.create_endpoint(
        application_id=other_app_id,
        url="https://other.test/hook",
        secret=b"other-secret",
        events=["up"],
        enabled=True,
    )
    now = datetime.now(timezone.utc)
    repository.deliveries.extend(
        [
            DeliveryRecord(
                id=1,
                webhook_id=webhook_id,
                application_id=app_id,
                event_id=uuid4(),
                event_type="up",
                status="success",
                attempts=1,
                last_status_code=200,
                created_at=now,
            ),
            DeliveryRecord(
                id=2,
                webhook_id=other.id,
                application_id=other_app_id,
                event_id=uuid4(),
                event_type="up",
                status="success",
                attempts=1,
                created_at=now,
            ),
        ]
    )
    async with await _client(application) as client:
        response = await client.get(
            f"/internal/v1/webhooks/{webhook_id}/deliveries",
            headers=_headers(app_id),
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body) == 1
    assert body[0]["webhook_id"] == str(webhook_id)
    assert body[0]["application_id"] == str(app_id)
    assert "secret" not in body[0]


async def test_create_defaults_events_and_enabled(context):
    app_id, application, _repository = context
    async with await _client(application) as client:
        response = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://example.test/hook"},
        )

    assert response.status_code == 201
    assert response.json()["events"] == ["up"]
    assert response.json()["enabled"] is True


class _DeliveryRepository:
    def __init__(self) -> None:
        self.records: dict[tuple[UUID, UUID], DeliveryRecord] = {}

    async def find(
        self, webhook_id: UUID, event_id: UUID
    ) -> DeliveryRecord | None:
        return self.records.get((webhook_id, event_id))

    async def save(self, record: DeliveryRecord) -> DeliveryRecord:
        if record.id is None:
            record = DeliveryRecord(
                **{
                    **record.__dict__,
                    "id": len(self.records) + 1,
                }
            )
        self.records[(record.webhook_id, record.event_id)] = record
        return record


async def test_api_created_webhook_is_delivered_by_tenant_worker(context):
    app_id, application, repository = context
    async with await _client(application) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=_headers(app_id),
            json={"url": "https://integrator.test/hook", "events": ["up"]},
        )
    assert created.status_code == 201, created.text
    webhook = created.json()

    delivered: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        delivered.append(request)
        return httpx.Response(200, json={"ok": True}, request=request)

    service = WebhookDeliveryService(
        _DeliveryRepository(),
        transport=httpx.MockTransport(handler),
    )
    dispatcher = WebhookDispatcher(repository, service)
    try:
        result = await dispatcher.dispatch(
            str(app_id),
            {
                "app_id": str(app_id),
                "dev_eui": "aabbcc",
                "event_type": "up",
                "payload": {"temperature": 21.5},
                "timestamp": "2026-12-12T12:00:00Z",
                "envelope_id": str(uuid4()),
            },
        )
    finally:
        await service.close()

    assert result == 1
    assert len(delivered) == 1
    assert str(delivered[0].url) == webhook["url"]
    assert delivered[0].headers["X-Linx-Event"] == "up"


def _candidate_database_urls():
    for variable in (
        "TELEMETRY_TEST_DATABASE_URL",
        "TELEMETRY_STORE_URL",
        "DATABASE_URL",
    ):
        value = (os.getenv(variable) or "").strip()
        if value:
            yield value
    yield "postgresql://linx:ci-db-pass@localhost:55432/linx"
    yield "postgresql://tenant:tenantpass@localhost:5433/telemetry"
    yield "postgresql://linx:ci-db-pass@localhost:5432/linx"


@asynccontextmanager
async def _sqlalchemy_repository():
    raw_url = None
    admin_engine = None
    for candidate in _candidate_database_urls():
        engine = create_async_engine(_async_database_url(candidate))
        try:
            async with asyncio.timeout(3):
                async with engine.begin() as connection:
                    await connection.execute(text("SELECT 1"))
        except Exception:
            await engine.dispose()
            continue
        raw_url = candidate
        admin_engine = engine
        break
    if raw_url is None or admin_engine is None:
        pytest.skip(
            "Postgres indisponível para o teste de integração do repositório"
        )

    schema = f"webhook_admin_test_{uuid4().hex[:10]}"
    original_factory = webhook_admin_module.create_async_engine

    def _scoped_factory(url: str, **kwargs):
        connect_args = dict(kwargs.pop("connect_args", None) or {})
        server_settings = dict(connect_args.get("server_settings") or {})
        server_settings["search_path"] = schema
        connect_args["server_settings"] = server_settings
        return original_factory(url, connect_args=connect_args, **kwargs)

    data_engine = create_async_engine(
        _async_database_url(raw_url),
        connect_args={"server_settings": {"search_path": schema}},
    )
    repository = SqlAlchemyWebhookAdminRepository(raw_url)
    try:
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        async with data_engine.begin() as connection:
            await connection.run_sync(WebhookEndpointModel.metadata.create_all)
        webhook_admin_module.create_async_engine = _scoped_factory
        await repository.connect()
        yield repository, data_engine
    finally:
        webhook_admin_module.create_async_engine = original_factory
        await repository.close()
        await data_engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(
                text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            )
        await admin_engine.dispose()


async def test_sqlalchemy_repository_crud_in_local_tables():
    app_a = uuid4()
    app_b = uuid4()
    async with _sqlalchemy_repository() as (repository, _data_engine):
        first = await repository.create_endpoint(
            application_id=app_a,
            url="https://example.test/first",
            secret=b"first-secret",
            events=["up"],
            enabled=True,
        )
        second = await repository.create_endpoint(
            application_id=app_a,
            url="https://example.test/second",
            secret=b"second-secret",
            events=["up", "down"],
            enabled=True,
        )
        other = await repository.create_endpoint(
            application_id=app_b,
            url="https://example.test/other",
            secret=b"other-secret",
            events=["up"],
            enabled=True,
        )

        assert first.id != second.id
        assert first.application_id == app_a
        assert first.created_at is not None
        assert first.updated_at is not None

        loaded = await repository.get_endpoint(app_a, first.id)
        assert loaded is not None
        assert loaded.secret == b"first-secret"
        assert await repository.get_endpoint(app_b, first.id) is None

        listed = await repository.list_endpoints(app_a, skip=0, limit=100)
        assert [item.id for item in listed] == [first.id, second.id]
        paged = await repository.list_endpoints(app_a, skip=1, limit=1)
        assert [item.id for item in paged] == [second.id]
        assert [
            item.id
            for item in await repository.list_endpoints(
                app_b, skip=0, limit=100
            )
        ] == [other.id]

        assert (
            await repository.update_endpoint(
                app_b, first.id, {"enabled": False}
            )
            is None
        )
        updated = await repository.update_endpoint(
            app_a,
            first.id,
            {
                "url": "https://example.test/updated",
                "events": ["down"],
                "enabled": False,
            },
        )
        assert updated is not None
        assert updated.url == "https://example.test/updated"
        assert updated.events == ["down"]
        assert updated.enabled is False
        assert updated.secret == b"first-secret"
        assert updated.updated_at >= updated.created_at

        assert await repository.delete_endpoint(app_b, first.id) is False
        assert await repository.delete_endpoint(app_a, first.id) is True
        assert await repository.get_endpoint(app_a, first.id) is None
        assert await repository.delete_endpoint(app_a, first.id) is False


async def test_sqlalchemy_repository_filters_deliveries():
    app_a = uuid4()
    app_b = uuid4()
    async with _sqlalchemy_repository() as (repository, data_engine):
        first = await repository.create_endpoint(
            application_id=app_a,
            url="https://example.test/first",
            secret=b"first-secret",
            events=["up"],
            enabled=True,
        )
        second = await repository.create_endpoint(
            application_id=app_a,
            url="https://example.test/second",
            secret=b"second-secret",
            events=["up"],
            enabled=True,
        )
        other = await repository.create_endpoint(
            application_id=app_b,
            url="https://example.test/other",
            secret=b"other-secret",
            events=["up"],
            enabled=True,
        )
        base = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
        async with AsyncSession(data_engine) as session:
            session.add_all(
                [
                    WebhookDeliveryModel(
                        webhook_id=first.id,
                        application_id=app_a,
                        event_id=uuid4(),
                        event_type="up",
                        status="success",
                        attempts=1,
                        last_status_code=200,
                        created_at=base,
                        completed_at=base,
                    ),
                    WebhookDeliveryModel(
                        webhook_id=first.id,
                        application_id=app_a,
                        event_id=uuid4(),
                        event_type="up",
                        status="failed",
                        attempts=2,
                        last_status_code=503,
                        created_at=base + timedelta(seconds=5),
                    ),
                    WebhookDeliveryModel(
                        webhook_id=second.id,
                        application_id=app_a,
                        event_id=uuid4(),
                        event_type="up",
                        status="success",
                        attempts=1,
                        created_at=base,
                    ),
                    WebhookDeliveryModel(
                        webhook_id=other.id,
                        application_id=app_b,
                        event_id=uuid4(),
                        event_type="up",
                        status="success",
                        attempts=1,
                        created_at=base,
                    ),
                ]
            )
            await session.commit()

        deliveries = await repository.list_deliveries(
            app_a, first.id, skip=0, limit=10
        )
        assert len(deliveries) == 2
        assert [item.status for item in deliveries] == ["failed", "success"]
        assert all(item.webhook_id == first.id for item in deliveries)
        assert all(item.application_id == app_a for item in deliveries)
        assert [item.id for item in deliveries] == sorted(
            [item.id for item in deliveries], reverse=True
        )

        paged = await repository.list_deliveries(
            app_a, first.id, skip=1, limit=1
        )
        assert [item.status for item in paged] == ["success"]
        assert (
            await repository.list_deliveries(app_b, first.id, skip=0, limit=10)
            == []
        )
