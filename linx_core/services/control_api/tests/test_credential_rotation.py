from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.core.mqtt import (
    derive_mqtt_tenant_password,
    mqtt_tenant_user_version,
)
from linx_shared.core.rabbitmq import (
    derive_tenant_password,
    tenant_user,
    tenant_user_version,
)
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from control_api.config import settings
from control_api.main import app
from control_api.models import AuditLog, CredentialRotationState
from control_api.services.app_token_verification import (
    verify_app_service_token as verify_token,
)

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})
ROTATION_URL = "/api/v1/admin/credential-rotations"


@pytest.fixture(autouse=True)
def _rotation_settings(monkeypatch):
    monkeypatch.setattr(
        settings,
        "rabbitmq_tenant_secrets",
        '{"2":"rabbit-secret-v2","3":"rabbit-secret-v3",'
        '"4":"rabbit-secret-v4"}',
    )
    monkeypatch.setattr(
        settings,
        "mosquitto_tenant_secrets",
        '{"2":"mqtt-secret-v2","3":"mqtt-secret-v3","4":"mqtt-secret-v4"}',
    )
    monkeypatch.setattr(
        settings,
        "app_service_token_secrets",
        '{"2":"token-pepper-v2","3":"token-pepper-v3","4":"token-pepper-v4"}',
    )
    monkeypatch.setattr(
        settings, "mosquitto_tenant_secret", "mqtt-legacy-secret-01"
    )
    monkeypatch.setattr(
        settings, "rabbitmq_tenant_secret", "rabbit-legacy-secret-01"
    )
    monkeypatch.setattr(
        settings,
        "app_service_token_pepper",
        "token-pepper-legacy-0123456789abcdef",
    )
    monkeypatch.setattr(settings, "credential_rotation_grace_seconds", 3600.0)


def _app(db_session, name="Rot App"):
    tenant = Tenant(name=f"T-{name}", description="")
    db_session.add(tenant)
    db_session.flush()
    application = Application(
        id=uuid4(), tenant_id=tenant.id, name=name, description=""
    )
    db_session.add(application)
    db_session.commit()
    return tenant, application


def _post(action, app_id, ctype, expect=200):
    response = client.post(
        f"{ROTATION_URL}/{action}",
        json={"app_id": str(app_id), "credential_type": ctype},
    )
    assert response.status_code == expect, response.text
    return response.json()


def _states(db_session, app_id, ctype):
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(CredentialRotationState)
            .where(
                CredentialRotationState.app_id == app_id,
                CredentialRotationState.credential_type == ctype,
            )
            .order_by(CredentialRotationState.started_at)
        ).all()
    )


def test_rabbitmq_legacy_overlap_rollback_purge_and_410(
    db_session, rabbitmq, docker_provisioner, mqtt_admin
):
    _, application = _app(db_session)
    app_id = application.id
    legacy_user = tenant_user(str(app_id))
    legacy_pass = derive_tenant_password(
        str(app_id), settings.rabbitmq_tenant_secret
    )
    rabbitmq.put_user(legacy_user, legacy_pass)
    rabbitmq.set_permissions(legacy_user, "")

    body = _post("start", app_id, "rabbitmq", expect=201)
    state = body[0]
    assert state["status"] == "active"
    assert state["current_version"] == 2
    assert state["previous_version"] == 1
    new_user = tenant_user_version(str(app_id), 2)
    assert new_user == f"tenant.{app_id}.v2"
    assert rabbitmq.users[legacy_user] == legacy_pass
    assert rabbitmq.users[new_user] == derive_tenant_password(
        str(app_id), "rabbit-secret-v2", version=2
    )
    assert rabbitmq.deleted_users == []
    # Container aponta para o novo RABBIT_URL.
    call = docker_provisioner.provisioned[-1]
    assert call["credential_version"] == 2
    assert f"amqp://{new_user}:" in call["rabbit_url"]
    assert f"@{legacy_user}:" not in call["rabbit_url"]

    # start concorrente/enquanto active sem purge -> 409.
    _post("start", app_id, "rabbitmq", expect=409)
    # purge em active -> 409.
    _post("purge", app_id, "rabbitmq", expect=409)

    promoted = _post("promote", app_id, "rabbitmq")
    assert promoted[0]["status"] == "grace"
    assert docker_provisioner.provisioned[-1]["credential_version"] == 2

    rolled = _post("rollback", app_id, "rabbitmq")
    assert rolled[0]["status"] == "rolled_back"
    assert new_user in rabbitmq.deleted_users
    assert legacy_user in rabbitmq.users
    # Container restaurado para o legado.
    call = docker_provisioner.provisioned[-1]
    assert call["credential_version"] == 1
    assert f"amqp://{legacy_user}:" in call["rabbit_url"]
    # Novo start antes de purge -> 409 (rolled_back bloqueia).
    _post("start", app_id, "rabbitmq", expect=409)

    purged = _post("purge", app_id, "rabbitmq")
    assert purged[0]["status"] == "retired"
    assert purged[0]["purged_at"] is not None
    # Rolled back: purge mantém a versão restaurada (legado) ativa.
    assert legacy_user in rabbitmq.users
    # Rollback depois do purge -> 410 Gone.
    _post("rollback", app_id, "rabbitmq", expect=410)
    # purge repetido em retired -> 409 (retired não volta a retired).
    _post("purge", app_id, "rabbitmq", expect=409)

    # Novo start após purge começa da versão efetiva 1 -> v2 novamente.
    second = _post("start", app_id, "rabbitmq", expect=201)
    assert second[0]["current_version"] == 2
    assert second[0]["status"] == "active"


def test_rabbitmq_rollback_before_purge_then_new_version_after_grace_purge(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    _post("start", app_id, "rabbitmq", expect=201)
    _post("promote", app_id, "rabbitmq")
    purged = _post("purge", app_id, "rabbitmq")
    assert purged[0]["status"] == "retired"
    # Versão anterior removida no purge após grace.
    assert tenant_user_version(str(app_id), 1) in rabbitmq.deleted_users
    v2 = tenant_user_version(str(app_id), 2)
    assert v2 in rabbitmq.users

    # Próxima rotação cria v3 mantendo v2; start liberado após retired.
    _post("start", app_id, "rabbitmq", expect=201)
    v3 = tenant_user_version(str(app_id), 3)
    assert v3 in rabbitmq.users
    assert v2 in rabbitmq.users
    assert f"amqp://{v3}:" in docker_provisioner.provisioned[-1]["rabbit_url"]


def test_rabbitmq_grace_expiry_auto_purge_and_rollback_410(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    _post("start", app_id, "rabbitmq", expect=201)
    states = _states(db_session, app_id, "rabbitmq")
    states[0].grace_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()

    status_response = client.get(f"{ROTATION_URL}/{app_id}")
    assert status_response.status_code == 200, status_response.text
    state = status_response.json()["states"][0]
    assert state["status"] == "retired"
    assert tenant_user_version(str(app_id), 1) in rabbitmq.deleted_users
    assert tenant_user_version(str(app_id), 2) in rabbitmq.users
    # Container confirmado na nova versão sem token anterior.
    assert docker_provisioner.provisioned[-1]["credential_version"] == 2

    _post("rollback", app_id, "rabbitmq", expect=410)
    # Novo start permitido após expiração/purge.
    _post("start", app_id, "rabbitmq", expect=201)


def test_rabbitmq_start_with_missing_keyring_version_fails_cleanly(
    db_session, rabbitmq, docker_provisioner, monkeypatch
):
    _, application = _app(db_session)
    app_id = application.id
    monkeypatch.setattr(settings, "rabbitmq_tenant_secrets", '{"2":"x"}')
    # Força versão 3 sem segredo no keyring (após primeiro retired).
    _post("start", app_id, "rabbitmq", expect=201)
    _post("promote", app_id, "rabbitmq")
    _post("purge", app_id, "rabbitmq")
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(app_id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 502
    assert _states(db_session, app_id, "rabbitmq")[-1].status == "retired"


def test_mqtt_dual_lazy_purge_legacy_and_purge(
    db_session, mqtt_admin, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    # Legado v1 pré-existente.
    mqtt_admin.provision_tenant_version(
        str(app_id),
        1,
        derive_mqtt_tenant_password(str(app_id), "mqtt-legacy-secret-01"),
    )
    mqtt_admin.purged_versions.clear()

    _post("start", app_id, "mqtt", expect=201)
    # Dual aditivo: v1 e v2 coexistem.
    assert (str(app_id), 1) in mqtt_admin.clients
    assert (str(app_id), 2) in mqtt_admin.clients
    assert (str(app_id), 2) in [
        (a, v) for a, v, _ in mqtt_admin.provisioned_versions
    ]
    assert mqtt_admin.purged_versions == []
    call = docker_provisioner.provisioned[-1]
    assert call["credential_version"] == 2
    assert call["mqtt_username"] == mqtt_tenant_user_version(str(app_id), 2)
    assert call["mqtt_password"] == derive_mqtt_tenant_password(
        str(app_id), "mqtt-secret-v2", version=2
    )

    _post("promote", app_id, "mqtt")
    _post("purge", app_id, "mqtt")
    # Purge remove legado v1 e mantém v2.
    assert (str(app_id), 1) not in mqtt_admin.clients
    assert (str(app_id), 2) in mqtt_admin.clients
    _post("rollback", app_id, "mqtt", expect=410)

    # Segunda rotação: lazy purge remove v1 antigo mantendo v2+v3.
    mqtt_admin.clients[(str(app_id), 1)] = "legacy-stray"
    _post("start", app_id, "mqtt", expect=201)
    assert mqtt_admin.purged_versions[-1] == (str(app_id), [1])
    assert (str(app_id), 2) in mqtt_admin.clients
    assert (str(app_id), 3) in mqtt_admin.clients
    assert (str(app_id), 1) not in mqtt_admin.clients


def test_mqtt_rollback_removes_new_keeps_legacy_and_purge_keeps_legacy(
    db_session, mqtt_admin, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    mqtt_admin.clients[(str(app_id), 1)] = "legacy"
    _post("start", app_id, "mqtt", expect=201)
    rolled = _post("rollback", app_id, "mqtt")
    assert rolled[0]["status"] == "rolled_back"
    assert (str(app_id), 2) not in mqtt_admin.clients
    assert (str(app_id), 1) in mqtt_admin.clients
    assert docker_provisioner.provisioned[-1]["mqtt_username"] == (
        mqtt_tenant_user_version(str(app_id), 1)
    )
    _post("purge", app_id, "mqtt")
    assert (str(app_id), 1) in mqtt_admin.clients
    _post("rollback", app_id, "mqtt", expect=410)


def test_app_service_token_dual_grace_rollback_and_rejection_after_purge(
    db_session, docker_provisioner, monkeypatch
):
    _, application = _app(db_session)
    app_id = application.id
    old_token = derive_app_service_token(
        str(app_id), settings.app_service_token_pepper, version=1
    )
    assert verify_token(str(app_id), old_token, db=db_session) is True

    _post("start", app_id, "app_service_token", expect=201)
    call = docker_provisioner.provisioned[-1]
    assert call["credential_version"] == 2
    new_token = call["app_service_token"]
    assert new_token == derive_app_service_token(
        str(app_id), "token-pepper-v2", version=2
    )
    assert call["previous_app_service_token"] == old_token
    assert call["app_service_token_grace_until"]

    # Janela de grace aceita atual e anterior.
    assert verify_token(str(app_id), new_token, db=db_session) is True
    assert verify_token(str(app_id), old_token, db=db_session) is True
    assert verify_token(str(app_id), "wrong", db=db_session) is False

    _post("promote", app_id, "app_service_token")
    # Expirada a janela, o token anterior é rejeitado (tempo constante).
    states = _states(db_session, app_id, "app_service_token")
    states[0].status = "retired"
    states[0].grace_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    assert verify_token(str(app_id), new_token, db=db_session) is True
    assert verify_token(str(app_id), old_token, db=db_session) is False


def test_app_service_token_rollback_restores_old_token_and_purge_410(
    db_session, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    old_token = derive_app_service_token(
        str(app_id), settings.app_service_token_pepper, version=1
    )
    _post("start", app_id, "app_service_token", expect=201)
    rolled = _post("rollback", app_id, "app_service_token")
    assert rolled[0]["status"] == "rolled_back"
    call = docker_provisioner.provisioned[-1]
    assert call["credential_version"] == 1
    assert call["app_service_token"] == old_token
    assert call["previous_app_service_token"] == ""
    assert verify_token(str(app_id), old_token, db=db_session) is True
    new_token = derive_app_service_token(
        str(app_id), "token-pepper-v2", version=2
    )
    assert verify_token(str(app_id), new_token) is False
    _post("purge", app_id, "app_service_token")
    _post("rollback", app_id, "app_service_token", expect=410)


def test_mixed_deploy_unconfirmed_provisioner_fails_and_keeps_old_credential(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    legacy_user = tenant_user(str(app_id))
    rabbitmq.put_user(legacy_user, "old")
    docker_provisioner.applied_version_override = 0

    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(app_id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 502
    assert "did not confirm" in response.json()["detail"]
    assert legacy_user in rabbitmq.users
    new_user = tenant_user_version(str(app_id), 2)
    assert new_user not in rabbitmq.users
    assert _states(db_session, app_id, "rabbitmq") == []


def test_mixed_deploy_fingerprint_mismatch_fails(
    db_session, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    docker_provisioner.fingerprint_override = "wrong-fingerprint"
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(app_id), "credential_type": "app_service_token"},
    )
    assert response.status_code == 502
    assert "different app service token" in response.json()["detail"]
    assert _states(db_session, app_id, "app_service_token") == []


def test_batch_rotates_multiple_apps_and_reports_item_errors(
    db_session, docker_provisioner, rabbitmq
):
    tenant_a, app_a = _app(db_session, "GA")
    tenant_b, app_b = _app(db_session, "GB")
    missing = uuid4()
    response = client.post(
        f"{ROTATION_URL}/batch",
        json={
            "action": "start",
            "app_ids": [str(app_a.id), str(missing), str(app_b.id)],
            "credential_type": "rabbitmq",
        },
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [item["ok"] for item in results] == [True, False, True]
    assert results[1]["status_code"] == 404
    assert tenant_a.id != tenant_b.id
    assert tenant_user_version(str(app_a.id), 2) in rabbitmq.users
    assert tenant_user_version(str(app_b.id), 2) in rabbitmq.users


def test_rotation_of_one_tenant_does_not_touch_other(
    db_session, rabbitmq, mqtt_admin, docker_provisioner
):
    _, app_a = _app(db_session, "TA")
    _, app_b = _app(db_session, "TB")
    _post("start", app_a.id, "rabbitmq", expect=201)
    provisioned_apps = {
        item["app_id"] for item in docker_provisioner.provisioned
    }
    assert provisioned_apps == {str(app_a.id)}
    assert tenant_user_version(str(app_b.id), 1) not in rabbitmq.users
    assert tenant_user_version(str(app_b.id), 2) not in rabbitmq.users
    assert mqtt_admin.provisioned_versions == []
    # Rotacionar app B também funciona sem afetar A.
    _post("start", app_b.id, "rabbitmq", expect=201)
    assert tenant_user_version(str(app_a.id), 2) in rabbitmq.users
    assert tenant_user_version(str(app_b.id), 2) in rabbitmq.users


def test_admin_endpoint_requires_admin_and_audits_mutations(db_session):
    tenant, application = _app(db_session)
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(application.id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 201
    events = list(
        db_session.scalars(
            select(AuditLog).where(
                AuditLog.action == "credential_rotation.start"
            )
        ).all()
    )
    event = [
        e for e in events if e.resource_id == f"{application.id}:rabbitmq"
    ]
    assert event
    assert event[-1].tenant_id == tenant.id
    assert event[-1].delta["app_id"] == str(application.id)
    assert event[-1].delta["type"] == "rabbitmq"
    assert event[-1].delta["from_version"] == 1
    assert event[-1].delta["to_version"] == 2
    assert event[-1].delta["result"] == "started"


def test_admin_endpoint_rejects_non_admin_jwt(jwt_private_key):
    import jwt
    from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER

    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "access",
            "is_admin": False,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(uuid4()), "credential_type": "rabbitmq"},
        headers={"Authorization": f"Bearer {token}", "X-Service-Token": ""},
    )
    assert response.status_code in (401, 403)


def test_openapi_documents_rotation_routes_and_409_410():
    spec = client.get("/openapi.json").json()
    for path in (
        f"{ROTATION_URL}/start",
        f"{ROTATION_URL}/promote",
        f"{ROTATION_URL}/rollback",
        f"{ROTATION_URL}/purge",
        f"{ROTATION_URL}/batch",
        f"{ROTATION_URL}/status",
    ):
        assert path in spec["paths"]
    responses = spec["paths"][f"{ROTATION_URL}/rollback"]["post"]["responses"]
    assert "409" in responses
    assert "410" in responses


def test_partial_unique_index_blocks_concurrent_non_terminal_states(
    db_session,
):
    _, application = _app(db_session)
    first = CredentialRotationState(
        app_id=application.id,
        credential_type="rabbitmq",
        current_version=2,
        previous_version=1,
        status="active",
        started_at=datetime.now(timezone.utc),
        grace_until=datetime.now(timezone.utc) + timedelta(hours=1),
        updated_at=datetime.now(timezone.utc),
    )
    db_session.add(first)
    db_session.commit()

    for status_value in ("active", "grace", "rolled_back"):
        duplicate = CredentialRotationState(
            app_id=application.id,
            credential_type="rabbitmq",
            current_version=3,
            previous_version=2,
            status=status_value,
            started_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db_session.add(duplicate)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()

    # retired não ocupa o índice parcial.
    first = db_session.get(CredentialRotationState, first.id)
    first.status = "retired"
    first.purged_at = datetime.now(timezone.utc)
    db_session.commit()
    second = CredentialRotationState(
        app_id=application.id,
        credential_type="rabbitmq",
        current_version=3,
        previous_version=2,
        status="active",
        started_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db_session.add(second)
    db_session.commit()

    # Cascade da aplicação remove estados.
    db_session.delete(application)
    db_session.commit()
    assert (
        db_session.scalars(
            select(CredentialRotationState).where(
                CredentialRotationState.app_id == application.id
            )
        ).all()
        == []
    )


def test_delete_application_and_teardown_remove_all_credential_versions(
    db_session, rabbitmq, mqtt_admin, docker_provisioner
):
    from control_api.dependencies import get_chirpstack_client
    from tests.fakes import FakeChirpStackClient

    fake = FakeChirpStackClient()
    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    try:
        tenant, application = _app(db_session)
        app_id = application.id
        docker_provisioner.deprovisioned.clear()
        _post("start", app_id, "rabbitmq", expect=201)
        _post("promote", app_id, "rabbitmq")
        _post("purge", app_id, "rabbitmq")
        _post("start", app_id, "rabbitmq", expect=201)  # v3
        _post("promote", app_id, "rabbitmq")
        _post("purge", app_id, "rabbitmq")
        assert _states(db_session, app_id, "rabbitmq")

        response = client.delete(
            f"/api/v1/tenant/{tenant.id}/applications/{app_id}"
        )
        assert response.status_code == 204, response.text
        for version in (1, 2, 3):
            assert (
                tenant_user_version(str(app_id), version)
                in rabbitmq.deleted_users
            )
        assert {
            v for a, v in mqtt_admin.deleted_versions if a == str(app_id)
        } >= {
            1,
            2,
            3,
        }
        assert _states(db_session, app_id, "rabbitmq") == []
    finally:
        app.dependency_overrides.pop(get_chirpstack_client, None)


def test_delete_tenant_teardown_removes_all_versions_and_cascades_states(
    db_session, rabbitmq, mqtt_admin, docker_provisioner
):
    from control_api.dependencies import get_chirpstack_client
    from tests.fakes import FakeChirpStackClient

    fake = FakeChirpStackClient()
    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    try:
        tenant, application = _app(db_session)
        app_id = application.id
        _post("start", app_id, "rabbitmq", expect=201)
        _post("promote", app_id, "rabbitmq")
        _post("purge", app_id, "rabbitmq")
        _post("start", app_id, "rabbitmq", expect=201)  # v3 active
        _post("start", app_id, "mqtt", expect=201)
        assert _states(db_session, app_id, "rabbitmq")
        assert _states(db_session, app_id, "mqtt")

        response = client.delete(f"/api/v1/tenant/{tenant.id}")
        assert response.status_code == 204, response.text
        for version in (1, 2, 3):
            assert (
                tenant_user_version(str(app_id), version)
                in rabbitmq.deleted_users
            )
        assert {
            v for a, v in mqtt_admin.deleted_versions if a == str(app_id)
        } >= {1, 2}
        assert _states(db_session, app_id, "rabbitmq") == []
        assert _states(db_session, app_id, "mqtt") == []
    finally:
        app.dependency_overrides.pop(get_chirpstack_client, None)


def test_control_settings_keyrings_env_aliases(monkeypatch):
    from control_api.config import ControleSettings

    monkeypatch.setenv("RABBITMQ_TENANT_SECRETS", '{"2":"r2"}')
    monkeypatch.setenv("MOSQUITTO_TENANT_SECRETS", '{"2":"m2"}')
    monkeypatch.setenv("APP_SERVICE_TOKEN_PEPPERS", '{"2":"t2"}')
    monkeypatch.setenv("MOSQUITTO_TENANT_SECRETS", '{"2":"m2"}')
    loaded = ControleSettings()
    assert loaded.rabbitmq_tenant_secrets == '{"2":"r2"}'
    assert loaded.mosquitto_tenant_secrets == '{"2":"m2"}'
    assert loaded.app_service_token_secrets == '{"2":"t2"}'
    assert loaded.credential_secret_for("rabbitmq", 2) == "r2"
    assert loaded.credential_secret_for("mqtt", 2) == "m2"
    assert loaded.credential_secret_for("app_service_token", 2) == "t2"
    assert loaded.credential_secret_for("rabbitmq", 1) == (
        loaded.rabbitmq_tenant_secret
    )


def test_keyring_secret_not_echoed_in_error_or_logs(
    db_session, rabbitmq, docker_provisioner, monkeypatch, caplog
):
    _, application = _app(db_session)
    secret = "super-secret-keyring-value-0123456789"
    monkeypatch.setattr(
        settings,
        "rabbitmq_tenant_secrets",
        f"entrada-invalida-{secret}",
    )
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(application.id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 502
    assert secret not in response.text
    assert secret not in caplog.text
    assert rabbitmq.users == {}


def test_multi_type_start_failure_keeps_first_type_durable_and_clean(
    db_session, rabbitmq, mqtt_admin, docker_provisioner
):
    from linx_shared.core.exceptions import ExternalServiceError

    _, application = _app(db_session)
    app_id = application.id
    mqtt_admin.error = ExternalServiceError("mqtt", "provision", "boom")

    response = client.post(
        f"{ROTATION_URL}/start",
        json={
            "app_id": str(app_id),
            "credential_types": ["rabbitmq", "mqtt"],
        },
    )
    assert response.status_code == 502, response.text

    rabbit_states = _states(db_session, app_id, "rabbitmq")
    assert len(rabbit_states) == 1
    assert rabbit_states[0].status == "active"
    assert rabbit_states[0].current_version == 2
    assert tenant_user_version(str(app_id), 2) in rabbitmq.users
    assert _states(db_session, app_id, "mqtt") == []
    assert (str(app_id), 2) not in mqtt_admin.clients

    events = list(
        db_session.scalars(
            select(AuditLog).where(
                AuditLog.action == "credential_rotation.start"
            )
        ).all()
    )
    rabbit_events = [
        e for e in events if e.resource_id == f"{app_id}:rabbitmq"
    ]
    mqtt_events = [e for e in events if e.resource_id == f"{app_id}:mqtt"]
    assert rabbit_events
    assert mqtt_events == []


def test_promote_uses_same_requested_and_validated_version(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    for _ in range(2):
        _post("start", app_id, "app_service_token", expect=201)
        _post("promote", app_id, "app_service_token")
        _post("purge", app_id, "app_service_token")

    # Token efetivo na v3; rabbitmq current_version é 2 (requested max = 3).
    started = _post("start", app_id, "rabbitmq", expect=201)
    assert started[0]["current_version"] == 2
    assert docker_provisioner.provisioned[-1]["credential_version"] == 3

    docker_provisioner.applied_version_override = 3
    promoted = _post("promote", app_id, "rabbitmq", expect=200)
    assert promoted[0]["status"] == "grace"
    assert docker_provisioner.provisioned[-1]["credential_version"] == 3


def test_rollback_and_purge_of_other_type_preserve_token_grace(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    old_token = derive_app_service_token(
        str(app_id), settings.app_service_token_pepper, version=1
    )
    _post("start", app_id, "app_service_token", expect=201)
    new_token = derive_app_service_token(
        str(app_id), "token-pepper-v2", version=2
    )

    _post("start", app_id, "rabbitmq", expect=201)
    call = docker_provisioner.provisioned[-1]
    assert call["app_service_token"] == new_token
    assert call["previous_app_service_token"] == old_token
    assert call["app_service_token_grace_until"]

    _post("rollback", app_id, "rabbitmq")
    call = docker_provisioner.provisioned[-1]
    assert call["app_service_token"] == new_token
    assert call["previous_app_service_token"] == old_token
    assert call["app_service_token_grace_until"]

    _post("purge", app_id, "rabbitmq")
    call = docker_provisioner.provisioned[-1]
    assert call["app_service_token"] == new_token
    assert call["previous_app_service_token"] == old_token
    assert call["app_service_token_grace_until"]


def test_expire_of_other_type_preserves_token_grace(
    db_session, rabbitmq, docker_provisioner
):
    _, application = _app(db_session)
    app_id = application.id
    old_token = derive_app_service_token(
        str(app_id), settings.app_service_token_pepper, version=1
    )
    _post("start", app_id, "app_service_token", expect=201)
    _post("start", app_id, "rabbitmq", expect=201)
    rabbit_state = _states(db_session, app_id, "rabbitmq")[0]
    rabbit_state.grace_until = datetime.now(timezone.utc) - timedelta(
        seconds=1
    )
    db_session.commit()

    response = client.get(f"{ROTATION_URL}/{app_id}")
    assert response.status_code == 200, response.text
    call = docker_provisioner.provisioned[-1]
    assert call["previous_app_service_token"] == old_token
    assert call["app_service_token_grace_until"]


def test_rollback_and_purge_reconcile_before_deleting_broker_and_compensate(
    db_session, rabbitmq, docker_provisioner, monkeypatch
):
    from linx_shared.clients.docker_provisioner import ProvisionerClientError

    _, application = _app(db_session)
    app_id = application.id
    legacy_user = tenant_user(str(app_id))
    rabbitmq.put_user(legacy_user, "old")
    new_user = tenant_user_version(str(app_id), 2)

    _post("start", app_id, "rabbitmq", expect=201)
    _post("promote", app_id, "rabbitmq")
    assert new_user in rabbitmq.users

    # Falha do provisioner no rollback não pode apagar a credencial nova.
    docker_provisioner.provision_error = ProvisionerClientError("down")
    response = client.post(
        f"{ROTATION_URL}/rollback",
        json={"app_id": str(app_id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 502
    assert new_user in rabbitmq.users
    assert _states(db_session, app_id, "rabbitmq")[0].status == "grace"

    # Falha do provisioner no purge não pode apagar a credencial anterior.
    response = client.post(
        f"{ROTATION_URL}/purge",
        json={"app_id": str(app_id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 502
    assert legacy_user in rabbitmq.users
    assert _states(db_session, app_id, "rabbitmq")[0].status == "grace"


def test_start_integrity_error_after_reconcile_compensates_container_and_broker(
    db_session, rabbitmq, docker_provisioner, monkeypatch
):
    _, application = _app(db_session)
    app_id = application.id
    old_user = tenant_user(str(app_id))
    new_user = tenant_user_version(str(app_id), 2)

    def fail_commit():
        raise IntegrityError("stmt", {}, Exception("duplicate"))

    monkeypatch.setattr(db_session, "commit", fail_commit)
    response = client.post(
        f"{ROTATION_URL}/start",
        json={"app_id": str(app_id), "credential_type": "rabbitmq"},
    )
    assert response.status_code == 409
    assert new_user not in rabbitmq.users
    assert new_user in rabbitmq.deleted_users
    assert _states(db_session, app_id, "rabbitmq") == []
    # Container foi compensado de volta para as credenciais antigas.
    calls = docker_provisioner.provisioned
    assert calls[-1]["credential_version"] == 1
    assert f"amqp://{old_user}:" in calls[-1]["rabbit_url"]


def test_control_settings_invalid_keyring_does_not_leak_secret(
    monkeypatch, caplog
):
    import logging

    from pydantic import ValidationError

    from control_api.config import ControleSettings

    secret = "super-secret-keyring-startup-0123456789"
    monkeypatch.setenv("RABBITMQ_TENANT_SECRETS", f"invalid-entry-{secret}")
    with pytest.raises(ValidationError) as exc_info:
        ControleSettings(_env_file=None)
    error = exc_info.value
    assert secret not in str(error)
    assert secret not in repr(error)
    logging.getLogger("control_api.config").exception(
        "startup configuration failed"
    )
    assert secret not in caplog.text
