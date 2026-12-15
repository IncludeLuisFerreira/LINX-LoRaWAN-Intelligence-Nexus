"""Testes das rotas administrativas de webhook no edge do tenant."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.config import ConsumerSettings
from telemetry_edge.main import create_app
from telemetry_edge.webhook_delivery import DeliveryRecord

EDGE_TOKEN = "test-edge-token"
BASE_URL = "http://tenant-edge.test"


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
        edge_service_token=EDGE_TOKEN,
        control_api_url="http://control-api.test",
    )


def _headers(app_id: UUID) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": EDGE_TOKEN,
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
            headers={"X-Edge-Service-Token": EDGE_TOKEN},
        )

    assert body_mismatch.status_code == 404
    assert header_mismatch.status_code == 404
    assert missing_header.status_code == 401
    assert repository.create_calls == []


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

    assert missing.status_code == 401
    assert wrong.status_code == 401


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
