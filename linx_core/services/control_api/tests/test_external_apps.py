"""Rotas internas de aplicação (#367)."""

from tests.external_helpers import client


def test_get_app_returns_credential_app(external_context):
    credential = external_context.credential(["apps:read"])
    app_id = external_context.application.id

    response = client.get(
        f"/internal/v1/apps/{app_id}",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(app_id)
    assert body["name"] == "Fábrica"


def test_app_divergent_404(external_context):
    credential = external_context.credential(["apps:read"])
    other_app = external_context.create_app()

    # Header casa com a credencial; o path aponta para outra app.
    response = client.get(
        f"/internal/v1/apps/{other_app.id}",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
