"""Testes das rotas externas de network connections (#376)."""

import pytest
from linx_shared.models.network_connection import NetworkConnection

from control_api.main import app
from control_api.services.network_connection_service import (
    NetworkConnectionService,
    get_network_connection_service,
)
from tests.external_helpers import client

TTN_CONFIG = {
    "base_url": "https://eu1.cloud.thethings.network",
    "api_key": "NNSXS.super-secret",
    "application_id": "my-ttn-app",
}


class NoopAdapter:
    def validate_connection(self, connection: NetworkConnection) -> None:
        return None


@pytest.fixture(autouse=True)
def fake_service():
    adapter = NoopAdapter()
    service = NetworkConnectionService(
        adapter_factory=lambda connection: adapter
    )
    app.dependency_overrides[get_network_connection_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_network_connection_service, None)


def _credential(external_context, scopes):
    _, full_key = external_context.service.create(
        external_context.db,
        application_id=external_context.application.id,
        name="Integração externa",
        scopes=list(scopes),
        expires_at=None,
        created_by=None,
    )
    return {"Authorization": f"Bearer {full_key}"}


def _url(external_context, app_id=None) -> str:
    target = app_id or external_context.application.id
    return f"/api/v1/ext/v1/apps/{target}/network-connections"


def _payload() -> dict:
    return {
        "name": "TTN Europa",
        "provider_type": "ttn",
        "is_default": True,
        "config": dict(TTN_CONFIG),
    }


def test_list_requires_network_read(external_context):
    headers = _credential(external_context, ["apps:read"])

    response = client.get(_url(external_context), headers=headers)

    assert response.status_code == 403


def test_create_requires_network_write(external_context):
    headers = _credential(external_context, ["network:read"])

    response = client.post(
        _url(external_context), json=_payload(), headers=headers
    )

    assert response.status_code == 403


def test_app_divergent_404(external_context):
    headers = _credential(external_context, ["network:read"])
    other_app = external_context.create_app()

    response = client.get(
        _url(external_context, other_app.id), headers=headers
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_create_and_list_masked(external_context):
    headers = _credential(external_context, ["network:read", "network:write"])

    created = client.post(
        _url(external_context), json=_payload(), headers=headers
    )

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["ingest_token"].startswith("linx_ingest_")
    assert body["config"]["api_key"] == "***"
    assert body["config"]["base_url"] == TTN_CONFIG["base_url"]

    listing = client.get(_url(external_context), headers=headers)
    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1
    assert items[0]["config"]["api_key"] == "***"
    assert "ingest_token" not in items[0]


def test_duplicate_name_returns_409(external_context):
    headers = _credential(external_context, ["network:read", "network:write"])

    first = client.post(
        _url(external_context), json=_payload(), headers=headers
    )
    assert first.status_code == 201, first.text

    duplicate = client.post(
        _url(external_context), json=_payload(), headers=headers
    )

    assert duplicate.status_code == 409, duplicate.text
    assert "already exists" in duplicate.json()["detail"]

    listing = client.get(_url(external_context), headers=headers)
    assert len(listing.json()) == 1


def test_rotate_and_delete(external_context):
    headers = _credential(external_context, ["network:write"])

    created = client.post(
        _url(external_context), json=_payload(), headers=headers
    ).json()

    rotated = client.post(
        f"{_url(external_context)}/{created['id']}/rotate-ingest-token",
        headers=headers,
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["ingest_token"] != created["ingest_token"]

    deleted = client.delete(
        f"{_url(external_context)}/{created['id']}", headers=headers
    )
    assert deleted.status_code == 204

    listing = client.get(
        _url(external_context),
        headers=_credential(external_context, ["network:read"]),
    )
    assert listing.json() == []
