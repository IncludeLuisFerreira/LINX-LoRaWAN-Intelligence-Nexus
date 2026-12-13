"""Testes da autenticação da API externa por chave (#375)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.auth import (
    get_external_app_credential,
    get_ingest_connection,
    require_external_scope,
)
from control_api.services.api_credential_service import ApiCredentialService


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
def credential(db_session, application):
    credential, full_key = ApiCredentialService().create(
        db_session,
        application_id=application.id,
        name="Integração",
        scopes=["devices:read"],
        expires_at=None,
        created_by=None,
    )
    return credential, full_key


def _probe_app(db_session) -> TestClient:
    app = FastAPI()

    @app.get("/probe")
    def probe(
        credential=Depends(get_external_app_credential),
    ) -> dict[str, str]:
        return {"id": str(credential.id)}

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def test_valid_key_returns_credential(db_session, credential):
    stored, full_key = credential

    result = get_external_app_credential(
        authorization=f"Bearer {full_key}", db=db_session
    )

    assert result.id == stored.id
    assert result.application_id == stored.application_id


def test_invalid_key_401(db_session, application):
    with pytest.raises(Exception) as exc:
        get_external_app_credential(
            authorization="Bearer linx_live_invalid", db=db_session
        )

    assert getattr(exc.value, "status_code", None) == 401


def test_revoked_401(db_session, credential):
    stored, full_key = credential
    ApiCredentialService().revoke(db_session, stored.id)

    with pytest.raises(Exception) as exc:
        get_external_app_credential(
            authorization=f"Bearer {full_key}", db=db_session
        )

    assert getattr(exc.value, "status_code", None) == 401


def test_expired_401(db_session, credential):
    stored, full_key = credential
    stored.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    with pytest.raises(Exception) as exc:
        get_external_app_credential(
            authorization=f"Bearer {full_key}", db=db_session
        )

    assert getattr(exc.value, "status_code", None) == 401


def test_jwt_not_accepted_401(db_session, access_token):
    response = _probe_app(db_session).get(
        "/probe", headers={"Authorization": f"Bearer {access_token}"}
    )

    assert response.status_code == 401


def test_x_service_token_not_accepted_401(db_session):
    response = _probe_app(db_session).get(
        "/probe",
        headers={
            "X-Service-Token": "test-service-token-0123456789abcdef",
            "X-Edge-Service-Token": "test-edge-service-token-0123456789abcdef",
        },
    )

    assert response.status_code == 401


def test_missing_scope_403(db_session, credential):
    stored, _ = credential
    dependency = require_external_scope("devices:write")

    with pytest.raises(Exception) as exc:
        dependency(credential=stored)

    assert getattr(exc.value, "status_code", None) == 403


def test_ingest_missing_connection_404(db_session):
    with pytest.raises(Exception) as exc:
        get_ingest_connection(
            "11111111-1111-1111-1111-111111111111",
            authorization="Bearer linx_live_x",
            db=db_session,
        )

    assert getattr(exc.value, "status_code", None) == 404
