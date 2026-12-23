from datetime import datetime, timezone
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.models import DownlinkQueue


def test_downlink_queue_preserves_binary_payload_and_defaults(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")  # cria um tenant com id random
    application = Application(  # cria uma app com id random no tenant anterior
        id=uuid4(), tenant_id=tenant.id, name="APP-TESTE"
    )
    db_session.add_all(
        [tenant, application]
    )  # adiciona tenant e app no database
    db_session.commit()

    row = DownlinkQueue(
        tenant_id=tenant.id,
        application_id=application.id,
        dev_eui="1122334455667788",
        payload=b"\x00\x01\xff",
        f_port=10,
        confirmed=True,
        scheduled_at=datetime.now(timezone.utc),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)

    assert row.status == "pending"
    assert row.attempts == 0
    assert row.payload == b"\x00\x01\xff"
    assert row.sent_at is None
    assert row.last_error is None
    assert row.provider_type == "chirpstack"
    assert row.claim_token is None
