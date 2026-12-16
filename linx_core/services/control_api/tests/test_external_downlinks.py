"""Rotas internas de downlinks (#367)."""

from uuid import uuid4

from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.device import Device
from sqlalchemy import select

from control_api.models import DownlinkQueue
from tests.external_helpers import client

DEV_EUI = "1122334455667788"


def _device(app_id, dev_eui: str = DEV_EUI) -> Device:
    return Device(
        id=uuid4(),
        dev_eui=dev_eui,
        app_id=app_id,
        device_profile_id=uuid4(),
        join_eui="0011223344556677",
        app_key=b"encrypted-app-key",
    )


def test_downlink_queued_202(external_context):
    credential = external_context.credential(["downlinks:write"])
    external_context.db.add(_device(external_context.application.id))
    external_context.db.commit()

    response = client.post(
        f"/internal/v1/apps/{external_context.application.id}"
        f"/devices/{DEV_EUI}/downlinks",
        headers=external_context.headers(credential),
        json={"payload": "AQID", "f_port": 10, "confirmed": True},
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"status": "queued"}
    assert external_context.chirpstack.enqueued == [
        (DEV_EUI, b"\x01\x02\x03", 10, True)
    ]


def test_internal_downlink_provider_failure_returns_202_and_queues(
    external_context,
):
    credential = external_context.credential(["downlinks:write"])
    external_context.db.add(_device(external_context.application.id))
    external_context.db.commit()
    external_context.chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )

    response = client.post(
        f"/internal/v1/apps/{external_context.application.id}"
        f"/devices/{DEV_EUI}/downlinks",
        headers=external_context.headers(credential),
        json={"payload": "AQID", "f_port": 10, "confirmed": True},
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"status": "queued"}
    row = external_context.db.scalar(select(DownlinkQueue))
    assert row is not None
    assert row.status == "pending"
    assert row.payload == b"\x01\x02\x03"
    assert row.f_port == 10
    assert row.confirmed is True


def test_downlink_of_device_in_other_app_404(external_context):
    credential = external_context.credential(["downlinks:write"])
    other_app = external_context.create_app()
    external_context.db.add(_device(other_app.id))
    external_context.db.commit()

    response = client.post(
        f"/internal/v1/apps/{external_context.application.id}"
        f"/devices/{DEV_EUI}/downlinks",
        headers=external_context.headers(credential),
        json={"payload": "AQID"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found!"}
    assert external_context.chirpstack.enqueued == []
