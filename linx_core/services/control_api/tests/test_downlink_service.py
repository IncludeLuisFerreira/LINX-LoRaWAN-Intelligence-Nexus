"""Testes do DownlinkService (#375/#376)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from sqlalchemy import func, select

from control_api.models import DownlinkQueue
from control_api.providers.base import (
    ProviderPermanentError,
    ProviderValidationError,
)
from control_api.services import downlink_service as downlink_service_module
from control_api.services.downlink_service import DownlinkService
from tests.fakes import FakeChirpStackClient

DEV_EUI = "1122334455667788"
PROFILE_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
DATA = b"\x01\x02\x03\x04"


@pytest.fixture
def application(db_session):
    tenant = Tenant(id=uuid.uuid4(), name="ACME")
    application = Application(
        id=uuid.uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()
    return application


@pytest.fixture
def chirpstack():
    return FakeChirpStackClient()


def _device(app_id, dev_eui: str = DEV_EUI) -> Device:
    return Device(
        dev_eui=dev_eui,
        app_id=app_id,
        device_profile_id=PROFILE_ID,
        join_eui="0011223344556677",
        app_key=b"encrypted",
    )


def test_enqueue_calls_chirpstack(db_session, application, chirpstack):
    db_session.add(_device(application.id))
    db_session.commit()

    response = DownlinkService().enqueue(
        db_session,
        chirpstack,
        application.id,
        DEV_EUI,
        DATA,
        f_port=10,
        confirmed=False,
    )

    assert response.status == "queued"
    assert chirpstack.enqueued == [(DEV_EUI, DATA, 10, False)]


def test_device_not_found_404(db_session, application, chirpstack):
    with pytest.raises(HTTPException) as exc:
        DownlinkService().enqueue(
            db_session,
            chirpstack,
            application.id,
            DEV_EUI,
            DATA,
            f_port=1,
            confirmed=False,
        )

    assert exc.value.status_code == 404
    assert exc.value.detail == "Device not found!"


def test_device_wrong_app_404(db_session, application, chirpstack):
    other = Application(
        id=uuid.uuid4(), tenant_id=application.tenant_id, name="Outra"
    )
    db_session.add(other)
    db_session.add(_device(other.id))
    db_session.commit()

    with pytest.raises(HTTPException) as exc:
        DownlinkService().enqueue(
            db_session,
            chirpstack,
            application.id,
            DEV_EUI,
            DATA,
            f_port=1,
            confirmed=False,
        )

    assert exc.value.status_code == 404
    assert chirpstack.enqueued == []


class RecordingAdapter:
    def __init__(self) -> None:
        self.connection = None
        self.calls: list[tuple[str, bytes, int, bool]] = []

    def send_downlink(self, dev_eui, data, f_port, confirmed, connection):
        self.connection = connection
        self.calls.append((dev_eui, data, f_port, confirmed))


def test_downlink_uses_default_adapter(db_session, application, monkeypatch):
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=uuid.uuid4().bytes * 2,
        is_default=True,
    )
    db_session.add(connection)
    db_session.commit()
    device = _device(application.id)
    device.network_connection_id = connection.id
    db_session.add(device)
    db_session.commit()

    adapter = RecordingAdapter()

    def factory(connection, **_kwargs):
        adapter.connection = connection
        return adapter

    monkeypatch.setattr(downlink_service_module, "get_adapter", factory)

    response = DownlinkService().enqueue(
        db_session,
        None,
        application.id,
        DEV_EUI,
        DATA,
        f_port=10,
        confirmed=True,
    )

    assert response.status == "queued"
    assert adapter.connection.provider_type == "ttn"
    assert adapter.calls == [(DEV_EUI, DATA, 10, True)]


def test_chirpstack_failure_enqueues_pending_with_original_payload(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    fixed = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    service = DownlinkService(
        max_attempts=3,
        backoff_seconds=2.0,
        backoff_max_seconds=30.0,
        now=lambda: fixed,
    )

    response = service.enqueue(
        db_session, chirpstack, application.id, DEV_EUI, DATA, 10, True
    )

    assert response.status == "queued"
    row = db_session.scalar(select(DownlinkQueue))
    assert row is not None
    assert row.status == "pending"
    assert row.attempts == 1
    assert row.payload == DATA
    assert row.f_port == 10
    assert row.confirmed is True
    assert row.dev_eui == DEV_EUI
    assert row.application_id == application.id
    assert row.tenant_id == application.tenant_id
    assert row.last_error == "boom"
    assert row.provider_type == "chirpstack"
    assert row.scheduled_at == fixed + timedelta(seconds=2)


def test_chirpstack_failure_at_max_attempts_marks_failed(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )

    with pytest.raises(HTTPException) as exc:
        DownlinkService(max_attempts=1).enqueue(
            db_session, chirpstack, application.id, DEV_EUI, DATA, 1, False
        )

    assert exc.value.status_code == 502
    row = db_session.scalar(select(DownlinkQueue))
    assert row.status == "failed"
    assert row.sent_at is None


class FailingAdapter:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def send_downlink(self, *args, **kwargs):
        raise self._error


def test_provider_failure_snapshots_provider_type(
    db_session, application, monkeypatch
):
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=uuid.uuid4().bytes * 2,
        is_default=True,
    )
    db_session.add(connection)
    db_session.commit()
    device = _device(application.id)
    device.network_connection_id = connection.id
    db_session.add(device)
    db_session.commit()
    monkeypatch.setattr(
        downlink_service_module,
        "get_adapter",
        lambda *args, **kwargs: FailingAdapter(
            ExternalServiceError("ttn", "send_downlink", "offline")
        ),
    )

    response = DownlinkService().enqueue(
        db_session, None, application.id, DEV_EUI, DATA, 10, True
    )

    assert response.status == "queued"
    row = db_session.scalar(select(DownlinkQueue))
    assert row is not None
    assert row.provider_type == "ttn"
    assert row.network_connection_id == connection.id


@pytest.mark.parametrize(
    "error",
    [
        ProviderValidationError("bad provider config"),
        ProviderPermanentError("status 400"),
    ],
)
def test_permanent_provider_error_returns_502_without_queue(
    db_session, application, monkeypatch, error
):
    db_session.add(_device(application.id))
    db_session.commit()
    monkeypatch.setattr(
        downlink_service_module,
        "get_adapter",
        lambda *args, **kwargs: FailingAdapter(error),
    )

    with pytest.raises(HTTPException) as exc:
        DownlinkService().enqueue(
            db_session, None, application.id, DEV_EUI, DATA, 10, True
        )

    assert exc.value.status_code == 502
    assert str(error) in exc.value.detail
    assert db_session.scalar(select(DownlinkQueue)) is None


def test_full_queue_rejects_with_503_without_new_row(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    existing = DownlinkQueue(
        tenant_id=application.tenant_id,
        application_id=application.id,
        dev_eui=DEV_EUI,
        payload=DATA,
        f_port=10,
        confirmed=False,
        scheduled_at=datetime.now(timezone.utc),
    )
    db_session.add(existing)
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )

    with pytest.raises(HTTPException) as exc:
        DownlinkService(max_queue_size=1).enqueue(
            db_session, chirpstack, application.id, DEV_EUI, DATA, 10, False
        )

    assert exc.value.status_code == 503
    total = db_session.scalar(select(func.count()).select_from(DownlinkQueue))
    assert total == 1


def test_backoff_caps_large_attempt_counts():
    service = DownlinkService(backoff_seconds=2.0, backoff_max_seconds=30.0)

    assert service._backoff(10_000) == timedelta(seconds=30)


def test_adapter_resolution_value_error_returns_502_without_queue(
    db_session, application, monkeypatch
):
    db_session.add(_device(application.id))
    db_session.commit()

    def fail(*args, **kwargs):
        raise ValueError("unsupported provider_type: 'bogus'")

    monkeypatch.setattr(downlink_service_module, "get_adapter", fail)

    with pytest.raises(HTTPException) as exc:
        DownlinkService().enqueue(
            db_session, None, application.id, DEV_EUI, DATA, 10, True
        )

    assert exc.value.status_code == 502
    assert "unsupported provider_type" in exc.value.detail
    assert db_session.scalar(select(DownlinkQueue)) is None


def test_max_attempts_one_full_queue_persists_failed_row(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    db_session.add(
        DownlinkQueue(
            tenant_id=application.tenant_id,
            application_id=application.id,
            dev_eui=DEV_EUI,
            payload=DATA,
            f_port=10,
            confirmed=False,
            scheduled_at=datetime.now(timezone.utc),
        )
    )
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )

    with pytest.raises(HTTPException) as exc:
        DownlinkService(max_attempts=1, max_queue_size=1).enqueue(
            db_session, chirpstack, application.id, DEV_EUI, DATA, 10, False
        )

    assert exc.value.status_code == 502
    rows = db_session.scalars(select(DownlinkQueue)).all()
    assert len(rows) == 2
    assert any(row.status == "failed" for row in rows)
