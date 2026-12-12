"""Rotas internas de configuração de webhooks (#367)."""

import uuid

from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint

from tests.external_helpers import client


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


def _webhook(external_context, app_id, *, url="https://example.test/hooks"):
    return WebhookEndpoint(
        id=uuid.uuid4(),
        application_id=app_id,
        url=url,
        secret=b"stored-secret",
        events=["up"],
        enabled=True,
    )


def test_create_returns_secret_once(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )

    created = _create_webhook(
        external_context,
        credential,
        events=["up", "down"],
    )

    assert created["url"] == "https://example.test/hooks"
    assert created["events"] == ["up", "down"]
    assert created["enabled"] is True
    assert created["application_id"] == str(external_context.application.id)
    assert isinstance(created["secret"], str)
    assert created["secret"]

    # A listagem nunca devolve o segredo (exibido apenas na criação).
    listing = client.get(
        _url(external_context),
        headers=external_context.headers(credential),
    )
    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1
    assert items[0]["id"] == created["id"]
    assert "secret" not in items[0]


def test_create_defaults_events_and_enabled(external_context):
    credential = external_context.credential(["webhooks:write"])

    created = _create_webhook(external_context, credential)

    assert created["events"] == ["up"]
    assert created["enabled"] is True


def test_list_masks_secret(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )
    _create_webhook(external_context, credential)
    other_app = external_context.create_app()
    external_context.db.add(_webhook(external_context, other_app.id))
    external_context.db.commit()

    response = client.get(
        _url(external_context),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 200, response.text
    items = response.json()
    assert len(items) == 1
    assert all("secret" not in item for item in items)
    assert items[0]["application_id"] == str(external_context.application.id)


def test_patch_updates_fields_without_touching_secret(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )
    created = _create_webhook(external_context, credential)

    response = client.patch(
        _url(external_context, f"/{created['id']}"),
        headers=external_context.headers(credential),
        json={"url": "https://example.test/updated", "enabled": False},
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["url"] == "https://example.test/updated"
    assert updated["enabled"] is False
    assert updated["events"] == ["up"]
    assert "secret" not in updated

    stored = external_context.db.get(WebhookEndpoint, uuid.UUID(created["id"]))
    assert stored.secret == created["secret"].encode("utf-8")


def test_patch_of_other_app_webhook_404(external_context):
    credential = external_context.credential(["webhooks:write"])
    other_app = external_context.create_app()
    other = _webhook(external_context, other_app.id)
    external_context.db.add(other)
    external_context.db.commit()

    response = client.patch(
        _url(external_context, f"/{other.id}"),
        headers=external_context.headers(credential),
        json={"enabled": False},
    )

    assert response.status_code == 404


def test_delete(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )
    created = _create_webhook(external_context, credential)

    deleted = client.delete(
        _url(external_context, f"/{created['id']}"),
        headers=external_context.headers(credential),
    )
    assert deleted.status_code == 204, deleted.text

    listing = client.get(
        _url(external_context),
        headers=external_context.headers(credential),
    )
    assert listing.json() == []

    again = client.delete(
        _url(external_context, f"/{created['id']}"),
        headers=external_context.headers(credential),
    )
    assert again.status_code == 404


def test_delete_of_other_app_webhook_404(external_context):
    credential = external_context.credential(["webhooks:write"])
    other_app = external_context.create_app()
    other = _webhook(external_context, other_app.id)
    external_context.db.add(other)
    external_context.db.commit()

    response = client.delete(
        _url(external_context, f"/{other.id}"),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 404
    assert external_context.db.get(WebhookEndpoint, other.id) is not None


def test_deliveries_list(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )
    created = _create_webhook(external_context, credential)
    webhook_id = uuid.UUID(created["id"])
    app_id = external_context.application.id

    other_app = external_context.create_app()
    other_webhook = _webhook(external_context, other_app.id)
    external_context.db.add(other_webhook)
    external_context.db.flush()

    external_context.db.add_all(
        [
            WebhookDelivery(
                webhook_id=webhook_id,
                application_id=app_id,
                event_id=uuid.uuid4(),
                event_type="up",
                status="success",
                attempts=1,
                last_status_code=200,
            ),
            WebhookDelivery(
                webhook_id=other_webhook.id,
                application_id=other_app.id,
                event_id=uuid.uuid4(),
                event_type="up",
                status="success",
                attempts=1,
            ),
        ]
    )
    external_context.db.commit()

    response = client.get(
        _url(external_context, f"/{created['id']}/deliveries"),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 200, response.text
    deliveries = response.json()
    assert len(deliveries) == 1
    assert deliveries[0]["webhook_id"] == created["id"]
    assert deliveries[0]["application_id"] == str(app_id)


def test_deliveries_of_other_app_webhook_404(external_context):
    credential = external_context.credential(["webhooks:read"])
    other_app = external_context.create_app()
    other = _webhook(external_context, other_app.id)
    external_context.db.add(other)
    external_context.db.commit()

    response = client.get(
        _url(external_context, f"/{other.id}/deliveries"),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 404


def test_app_divergence_404(external_context):
    credential = external_context.credential(
        ["webhooks:read", "webhooks:write"]
    )
    other_app = external_context.create_app()

    response = client.get(
        f"/internal/v1/apps/{other_app.id}/webhooks",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_missing_write_scope_403(external_context):
    credential = external_context.credential(["webhooks:read"])

    response = client.post(
        _url(external_context),
        headers=external_context.headers(credential),
        json={"url": "https://example.test/hooks"},
    )

    assert response.status_code == 403


def test_missing_read_scope_403(external_context):
    credential = external_context.credential(["webhooks:write"])

    response = client.get(
        _url(external_context),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 403
