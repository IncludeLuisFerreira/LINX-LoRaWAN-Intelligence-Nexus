"""Rotas internas de devices (#367)."""

from uuid import uuid4

from chirpstack_api import api
from linx_shared.models.device import Device

from tests.external_helpers import PROFILE_ID, client

DEV_EUI = "1122334455667788"


def _device(app_id, dev_eui: str) -> Device:
    return Device(
        id=uuid4(),
        dev_eui=dev_eui,
        app_id=app_id,
        device_profile_id=uuid4(),
        join_eui="0011223344556677",
        app_key=b"encrypted-app-key",
    )


def test_devices_list_isolated(external_context):
    credential = external_context.credential(["devices:read"])
    other_app = external_context.create_app()

    external_context.db.add(_device(external_context.application.id, DEV_EUI))
    external_context.db.add(_device(other_app.id, "2233445566778899"))
    external_context.db.commit()

    response = client.get(
        f"/internal/v1/apps/{external_context.application.id}/devices",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 200, response.text
    devices = response.json()
    assert [device["dev_eui"] for device in devices] == [DEV_EUI]
    assert all(
        device["app_id"] == str(external_context.application.id)
        for device in devices
    )


def test_device_create_and_delete(external_context):
    credential = external_context.credential(["devices:read", "devices:write"])
    external_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    app_id = external_context.application.id

    created = client.post(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
        json={
            "dev_eui": DEV_EUI,
            "join_eui": "0011223344556677",
            "app_key": "00112233445566778899aabbccddeeff",
            "device_profile_id": PROFILE_ID,
        },
    )

    assert created.status_code == 201, created.text
    assert created.json()["app_id"] == str(app_id)
    assert created.json()["dev_eui"] == DEV_EUI
    assert len(external_context.chirpstack.created) == 1
    assert external_context.chirpstack.created[0].application_id == str(app_id)

    listing = client.get(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
    )
    assert [device["dev_eui"] for device in listing.json()] == [DEV_EUI]

    deleted = client.delete(
        f"/internal/v1/apps/{app_id}/devices/{DEV_EUI}",
        headers=external_context.headers(credential),
    )
    assert deleted.status_code == 204, deleted.text
    assert external_context.chirpstack.deleted == [DEV_EUI]

    listing = client.get(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
    )
    assert listing.json() == []

    again = client.delete(
        f"/internal/v1/apps/{app_id}/devices/{DEV_EUI}",
        headers=external_context.headers(credential),
    )
    assert again.status_code == 404
    assert again.json() == {"detail": "Device not found!"}


def test_device_delete_of_other_app_404(external_context):
    credential = external_context.credential(["devices:write"])
    other_app = external_context.create_app()
    external_context.db.add(_device(other_app.id, DEV_EUI))
    external_context.db.commit()

    response = client.delete(
        f"/internal/v1/apps/{external_context.application.id}"
        f"/devices/{DEV_EUI}",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 404
    assert external_context.chirpstack.deleted == []


def _sensor_payload(sensor_type: str) -> dict:
    return {
        "dev_eui": DEV_EUI,
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": PROFILE_ID,
        "sensor_type": sensor_type,
    }


def test_device_create_expands_sensor_type(external_context):
    credential = external_context.credential(["devices:read", "devices:write"])
    external_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    app_id = external_context.application.id

    created = client.post(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
        json=_sensor_payload("temperature"),
    )

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["sensor_type"] == "temperature"
    assert [f["field_name"] for f in body["telemetry_fields"]] == [
        "temperature",
        "battery",
    ]

    listing = client.get(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
    )
    devices = listing.json()
    assert [f["field_name"] for f in devices[0]["telemetry_fields"]] == [
        "temperature",
        "battery",
    ]


def test_device_create_unknown_sensor_type_400(external_context):
    credential = external_context.credential(["devices:read", "devices:write"])
    external_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    app_id = external_context.application.id

    created = client.post(
        f"/internal/v1/apps/{app_id}/devices",
        headers=external_context.headers(credential),
        json=_sensor_payload("nope"),
    )

    assert created.status_code == 400
    assert created.json()["detail"] == "Unknown sensor_type"
    assert external_context.chirpstack.created == []
