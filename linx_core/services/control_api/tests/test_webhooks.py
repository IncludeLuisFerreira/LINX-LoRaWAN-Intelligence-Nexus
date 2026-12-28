"""Rotas internas de configuração de webhooks (#367).

O estado vive no ``telemetry_edge`` do tenant; estas rotas internas apenas
revalidam a credencial/escopo e encaminham ao edge, sem gravar linhas de
webhook no Postgres central.
"""

import socket
import uuid

import httpx
import pytest
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.security.egress import (
    resolve_outbound_target as real_resolve_outbound_target,
)
from sqlalchemy import func, select

from control_api.config import settings
from control_api.routes import webhooks
from tests.external_helpers import ExternalContext, client
from tests.test_webhooks_jwt import EDGE_URL, FakeEdge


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
    def fake_resolve(url: str):
        return real_resolve_outbound_target(
            url,
            resolver=lambda *_args: _addrinfo("93.184.216.34"),
        )

    monkeypatch.setattr(webhooks, "resolve_outbound_target", fake_resolve)


@pytest.fixture
def edge(monkeypatch) -> FakeEdge:
    fake = FakeEdge()
    monkeypatch.setattr(
        webhooks,
        "_get_edge_client",
        lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


@pytest.fixture
def edge_app(external_context, db_session) -> ExternalContext:
    db_session.add(
        ApplicationInstance(
            app_id=external_context.application.id,
            telemetry_edge_url=EDGE_URL,
        )
    )
    db_session.commit()
    return external_context


def _url(external_context, suffix: str = "") -> str:
    return (
        f"/internal/v1/apps/{external_context.application.id}/webhooks{suffix}"
    )


def _create_webhook(external_context, credential, **overrides) -> dict:
    payload = {"url": "https://example.test/hooks", **overrides}
    response = client.post(
        _url(external_context),
        headers=external_context.headers(credential),
        json=payload,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _central_webhook_count(external_context) -> int:
    return external_context.db.execute(
        select(func.count()).select_from(WebhookEndpoint)
    ).scalar_one()


def _central_delivery_count(external_context) -> int:
    return external_context.db.execute(
        select(func.count()).select_from(WebhookDelivery)
    ).scalar_one()


def test_create_returns_secret_once_and_proxies_without_central_row(
    edge, edge_app
):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])

    created = _create_webhook(
        edge_app,
        credential,
        events=["up", "down"],
    )

    assert created["url"] == "https://example.test/hooks"
    assert created["events"] == ["up", "down"]
    assert created["enabled"] is True
    assert created["application_id"] == str(edge_app.application.id)
    assert isinstance(created["secret"], str)
    assert created["secret"]
    assert _central_webhook_count(edge_app) == 0

    request = edge.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/internal/v1/webhooks"
    from linx_shared.security.secrets import derive_app_service_token

    assert request.headers["X-Edge-Service-Token"] == (
        derive_app_service_token(
            str(edge_app.application.id),
            settings.app_service_token_pepper,
        )
    )
    assert request.headers["X-Linx-App-Id"] == str(edge_app.application.id)

    listing = client.get(
        _url(edge_app),
        headers=edge_app.headers(credential),
    )
    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1
    assert items[0]["id"] == created["id"]
    assert "secret" not in items[0]
    assert _central_webhook_count(edge_app) == 0


def test_create_webhook_rejects_private_http_url(edge, edge_app):
    credential = edge_app.credential(["webhooks:write"])

    response = client.post(
        _url(edge_app),
        headers=edge_app.headers(credential),
        json={"url": "http://169.254.169.254/latest/meta-data"},
    )

    assert response.status_code == 422
    assert edge.requests == []


def test_create_rejects_hostname_resolving_private(
    edge, edge_app, monkeypatch
):
    credential = edge_app.credential(["webhooks:write"])

    def private_resolve(url: str):
        return real_resolve_outbound_target(
            url,
            resolver=lambda *_args: _addrinfo("127.0.0.1"),
        )

    monkeypatch.setattr(webhooks, "resolve_outbound_target", private_resolve)
    response = client.post(
        _url(edge_app),
        headers=edge_app.headers(credential),
        json={"url": "https://rebind.example/hooks"},
    )

    assert response.status_code == 422
    assert edge.requests == []


def test_update_rejects_hostname_resolving_private(
    edge, edge_app, monkeypatch
):
    credential = edge_app.credential(["webhooks:write"])
    created = _create_webhook(edge_app, credential)
    requests_before = len(edge.requests)

    def private_resolve(url: str):
        return real_resolve_outbound_target(
            url,
            resolver=lambda *_args: _addrinfo("10.0.0.5"),
        )

    monkeypatch.setattr(webhooks, "resolve_outbound_target", private_resolve)
    response = client.patch(
        _url(edge_app, f"/{created['id']}"),
        headers=edge_app.headers(credential),
        json={"url": "https://rebind.example/updated"},
    )

    assert response.status_code == 422
    assert len(edge.requests) == requests_before


def test_create_defaults_events_and_enabled(edge, edge_app):
    credential = edge_app.credential(["webhooks:write"])

    created = _create_webhook(edge_app, credential)

    assert created["events"] == ["up"]
    assert created["enabled"] is True


def test_list_masks_secret_and_isolates_by_edge_application(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    _create_webhook(edge_app, credential)

    response = client.get(
        _url(edge_app),
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 200, response.text
    items = response.json()
    assert len(items) == 1
    assert all("secret" not in item for item in items)
    assert items[0]["application_id"] == str(edge_app.application.id)


def test_patch_updates_edge_fields_without_touching_secret(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    created = _create_webhook(edge_app, credential)

    response = client.patch(
        _url(edge_app, f"/{created['id']}"),
        headers=edge_app.headers(credential),
        json={"url": "https://example.test/updated", "enabled": False},
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["url"] == "https://example.test/updated"
    assert updated["enabled"] is False
    assert updated["events"] == ["up"]
    assert "secret" not in updated
    assert edge.endpoints[created["id"]]["_secret"] == (
        created["secret"].encode("utf-8")
    )
    assert edge.requests[-1].method == "PATCH"
    assert _central_webhook_count(edge_app) == 0


def test_delete_and_missing_webhook_404(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    created = _create_webhook(edge_app, credential)

    deleted = client.delete(
        _url(edge_app, f"/{created['id']}"),
        headers=edge_app.headers(credential),
    )
    assert deleted.status_code == 204, deleted.text

    again = client.delete(
        _url(edge_app, f"/{created['id']}"),
        headers=edge_app.headers(credential),
    )
    assert again.status_code == 404
    assert _central_webhook_count(edge_app) == 0


def test_deliveries_proxy_and_do_not_write_central_rows(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    created = _create_webhook(edge_app, credential)
    edge.add_delivery(
        webhook_id=created["id"],
        application_id=str(edge_app.application.id),
    )

    response = client.get(
        _url(edge_app, f"/{created['id']}/deliveries"),
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 200, response.text
    deliveries = response.json()
    assert len(deliveries) == 1
    assert deliveries[0]["webhook_id"] == created["id"]
    assert deliveries[0]["application_id"] == str(edge_app.application.id)
    assert _central_delivery_count(edge_app) == 0


def test_app_divergence_404_without_calling_edge(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    other_app = edge_app.create_app()

    response = client.get(
        f"/internal/v1/apps/{other_app.id}/webhooks",
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
    assert edge.requests == []


def test_missing_write_scope_403(edge, edge_app):
    credential = edge_app.credential(["webhooks:read"])

    response = client.post(
        _url(edge_app),
        headers=edge_app.headers(credential),
        json={"url": "https://example.test/hooks"},
    )

    assert response.status_code == 403
    assert edge.requests == []


def test_missing_read_scope_403(edge, edge_app):
    credential = edge_app.credential(["webhooks:write"])

    response = client.get(
        _url(edge_app),
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 403
    assert edge.requests == []


def test_missing_edge_url_returns_503(edge, edge_app, monkeypatch):
    monkeypatch.setattr(settings, "telemetry_edge_url_template", "")
    instance = (
        edge_app.db.query(ApplicationInstance)
        .filter(ApplicationInstance.app_id == edge_app.application.id)
        .one()
    )
    instance.telemetry_edge_url = None
    edge_app.db.commit()
    credential = edge_app.credential(["webhooks:read"])

    response = client.get(
        _url(edge_app),
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Telemetry edge not configured for application"
    }
    assert edge.requests == []


def test_edge_unavailable_returns_502(edge, edge_app):
    credential = edge_app.credential(["webhooks:read"])
    edge.error = httpx.ConnectError("offline")

    response = client.get(
        _url(edge_app),
        headers=edge_app.headers(credential),
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry edge unavailable"}


def test_patch_rejects_empty_url_with_422(edge, edge_app):
    credential = edge_app.credential(["webhooks:write"])

    response = client.post(
        _url(edge_app),
        headers=edge_app.headers(credential),
        json={"url": "https://example.test/hooks"},
    )
    webhook_id = uuid.UUID(response.json()["id"])

    invalid = client.patch(
        _url(edge_app, f"/{webhook_id}"),
        headers=edge_app.headers(credential),
        json={"url": ""},
    )
    assert invalid.status_code == 422
    assert len(edge.requests) == 1


def test_rotate_secret_propagates_no_store_and_write_scope(edge, edge_app):
    credential = edge_app.credential(["webhooks:read", "webhooks:write"])
    created = _create_webhook(edge_app, credential)

    response = client.post(
        _url(edge_app, f"/{created['id']}/rotate-secret"),
        headers=edge_app.headers(credential),
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["secret"] == "whsec_rotated"
    assert edge.requests[-1].method == "POST"
    assert edge.requests[-1].url.path == (
        f"/internal/v1/webhooks/{created['id']}/rotate-secret"
    )

    read_only = edge_app.credential(["webhooks:read"])
    denied = client.post(
        _url(edge_app, f"/{created['id']}/rotate-secret"),
        headers=edge_app.headers(read_only),
    )
    assert denied.status_code == 403
