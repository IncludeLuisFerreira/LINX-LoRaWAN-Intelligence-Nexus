"""Aplicação de escopos e revalidação nas rotas externas internas (#367)."""

import uuid
from datetime import datetime, timedelta, timezone

from chirpstack_api import api

from tests.external_helpers import PROFILE_ID, client

DEV_EUI = "1122334455667788"


def _device_payload() -> dict:
    return {
        "dev_eui": DEV_EUI,
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": PROFILE_ID,
    }


def _apps_url(external_context) -> str:
    return f"/internal/v1/apps/{external_context.application.id}"


def test_apps_read_does_not_authorize_devices(external_context):
    credential = external_context.credential(["apps:read"])

    response = client.get(
        f"{_apps_url(external_context)}/devices",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 403


def test_devices_read_does_not_authorize_device_post(external_context):
    credential = external_context.credential(["devices:read"])
    external_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]

    response = client.post(
        f"{_apps_url(external_context)}/devices",
        headers=external_context.headers(credential),
        json=_device_payload(),
    )

    assert response.status_code == 403
    assert external_context.chirpstack.created == []


def test_downlinks_write_does_not_authorize_devices(external_context):
    credential = external_context.credential(["downlinks:write"])

    response = client.get(
        f"{_apps_url(external_context)}/devices",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 403


def test_no_relevant_scope_is_forbidden(external_context):
    credential = external_context.credential(["alerts:read"])

    response = client.get(
        _apps_url(external_context),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 403


def test_revoked_credential_401(external_context):
    credential = external_context.credential(["apps:read"])
    external_context.service.revoke(external_context.db, credential.id)

    response = client.get(
        _apps_url(external_context),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 401


def test_expired_credential_401(external_context):
    credential = external_context.credential(["apps:read"])
    credential.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    external_context.db.commit()

    response = client.get(
        _apps_url(external_context),
        headers=external_context.headers(credential),
    )

    assert response.status_code == 401


def test_unknown_credential_401(external_context):
    credential = external_context.credential(["apps:read"])
    headers = external_context.headers(credential)
    # UUID válido, mas sem credencial correspondente no banco.
    headers["X-Linx-Credential-Id"] = str(uuid.uuid4())

    response = client.get(_apps_url(external_context), headers=headers)

    assert response.status_code == 401


def test_app_header_mismatch_404(external_context):
    credential = external_context.credential(["apps:read"])
    other_app = external_context.create_app()

    # Path é da app da credencial, mas o header aponta para outra app.
    response = client.get(
        _apps_url(external_context),
        headers=external_context.headers(credential, app_id=other_app.id),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_missing_edge_token_401(external_context):
    credential = external_context.credential(["apps:read"])
    headers = external_context.headers(credential)
    headers.pop("X-Edge-Service-Token")

    response = client.get(_apps_url(external_context), headers=headers)

    assert response.status_code == 401


def test_missing_credential_header_401(external_context):
    credential = external_context.credential(["apps:read"])
    headers = external_context.headers(credential)
    headers.pop("X-Linx-Credential-Id")

    response = client.get(_apps_url(external_context), headers=headers)

    assert response.status_code == 401
