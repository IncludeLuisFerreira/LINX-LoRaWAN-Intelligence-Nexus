"""Rotas internas de validação de credencial e auditoria (#367).

As rotas ``/internal/v1/...`` são chamadas apenas pelo integration-edge e
exigem ``X-Edge-Service-Token``; nunca aceitam JWT de usuário.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.api_keys import KEY_PREFIX
from linx_shared.models.api_request_log import ApiRequestLog
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.security.internal_signature import sign_internal_request
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from control_api.config import settings
from control_api.main import app
from control_api.redis_client import get_redis
from control_api.services.api_credential_service import ApiCredentialService

client = TestClient(app)

VALIDATE_URL = "/internal/v1/api-credentials/validate"
LOGS_URL = "/internal/v1/api-request-logs"


def _app_headers(application) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": derive_app_service_token(
            str(application.id), settings.app_service_token_pepper
        ),
        "X-Linx-App-Id": str(application.id),
    }


@pytest.fixture
def application(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    return application


@pytest.fixture
def service():
    return ApiCredentialService(redis_client=get_redis())


def _create_credential(db_session, service, application, expires_at=None):
    credential, full_key = service.create(
        db_session,
        application_id=application.id,
        name="Integração",
        scopes=["devices:read"],
        expires_at=expires_at,
        created_by=None,
    )
    return credential, full_key


def test_validate_valid_key(db_session, application, service):
    credential, full_key = _create_credential(db_session, service, application)

    response = client.post(
        VALIDATE_URL, json={"key": full_key}, headers=_app_headers(application)
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "credential_id": str(credential.id),
        "application_id": str(application.id),
        "scopes": ["devices:read"],
        "expires_at": None,
    }


def test_validate_accepts_hmac_signature_without_static_edge_token(
    db_session, application, service
):
    credential, full_key = _create_credential(db_session, service, application)
    import json

    body = json.dumps({"key": full_key}, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        **sign_internal_request(
            settings.edge_service_token,
            "POST",
            VALIDATE_URL,
            body,
        ),
    }

    response = client.post(VALIDATE_URL, content=body, headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["credential_id"] == str(credential.id)


def test_validate_accepts_only_app_scoped_token_with_app_header(
    db_session, application, service
):
    credential, full_key = _create_credential(db_session, service, application)
    app_token = derive_app_service_token(
        str(application.id), settings.app_service_token_pepper
    )
    ok = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers={
            "X-Edge-Service-Token": app_token,
            "X-Linx-App-Id": str(application.id),
        },
    )
    other_token = derive_app_service_token(
        str(uuid4()), settings.app_service_token_pepper
    )
    wrong_app = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers={
            "X-Edge-Service-Token": other_token,
            "X-Linx-App-Id": str(application.id),
        },
    )
    global_with_app = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers={
            "X-Edge-Service-Token": settings.edge_service_token,
            "X-Linx-App-Id": str(application.id),
        },
    )
    legacy_global = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers={"X-Edge-Service-Token": settings.edge_service_token},
    )

    assert ok.status_code == 200, ok.text
    assert ok.json()["credential_id"] == str(credential.id)
    assert wrong_app.status_code == 401
    assert global_with_app.status_code == 401
    assert legacy_global.status_code == 401


def test_validate_invalid_401(db_session, application, service):
    response = client.post(
        VALIDATE_URL,
        json={"key": KEY_PREFIX + "x" * 43},
        headers=_app_headers(application),
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid API key"}


def test_validate_infrastructure_failure_503(
    db_session, application, monkeypatch
):
    def _raise(*_args, **_kwargs):
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(ApiCredentialService, "validate", _raise)

    response = client.post(
        VALIDATE_URL,
        json={"key": KEY_PREFIX + "x" * 43},
        headers=_app_headers(application),
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Credential validation unavailable"}


def test_validate_revoked_401(db_session, application, service):
    credential, full_key = _create_credential(db_session, service, application)
    service.revoke(db_session, credential.id)

    response = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers=_app_headers(application),
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid API key"}


def test_validate_expired_401(db_session, application, service):
    credential, full_key = _create_credential(db_session, service, application)
    # A criação rejeita expiração passada; força no banco.
    credential.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    response = client.post(
        VALIDATE_URL,
        json={"key": full_key},
        headers=_app_headers(application),
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid API key"}


def test_ingest_logs_batch(db_session, application, service):
    credential, _ = _create_credential(db_session, service, application)
    request_id = uuid4()
    batch = [
        {
            "credential_id": str(credential.id),
            "application_id": str(application.id),
            "method": "GET",
            "path": "/api/v1/ext/v1/apps",
            "status_code": 200,
            "latency_ms": 12,
            "client_ip": "203.0.113.10",
            "user_agent": "linx-client/1.0",
            "request_id": str(request_id),
            # Campos proibidos nunca são persistidos; devem ser ignorados.
            "authorization": "Bearer linx_live_secret",
            "body": {"secret": "nope"},
        },
        {
            "credential_id": str(credential.id),
            "application_id": str(application.id),
            "method": "POST",
            "path": "/api/v1/ext/v1/apps?token=secret",
            "status_code": 201,
            "latency_ms": 34,
            "client_ip": "198.51.100.20",
            "user_agent": "linx-client/2.0",
            "request_id": None,
        },
        # Entrada malformada: não pode derrubar o lote.
        {"path": "/broken", "status_code": "nope"},
    ]

    response = client.post(
        LOGS_URL, json=batch, headers=_app_headers(application)
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"ingested": 2, "skipped": 1}

    db_session.expire_all()
    rows = db_session.scalars(
        select(ApiRequestLog).order_by(ApiRequestLog.id)
    ).all()
    assert len(rows) == 2

    assert rows[0].credential_id == credential.id
    assert rows[0].application_id == application.id
    assert rows[0].method == "GET"
    assert rows[0].path == "/api/v1/ext/v1/apps"
    assert rows[0].status_code == 200
    assert rows[0].latency_ms == 12
    assert str(rows[0].client_ip) == "203.0.113.10"
    assert rows[0].user_agent == "linx-client/1.0"
    assert rows[0].request_id == request_id
    assert not hasattr(rows[0], "authorization")
    assert not hasattr(rows[0], "body")

    assert rows[1].method == "POST"
    assert rows[1].path == "/api/v1/ext/v1/apps"
    assert rows[1].status_code == 201
    assert rows[1].request_id is None


@pytest.mark.parametrize("url", [VALIDATE_URL, LOGS_URL])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Edge-Service-Token": "wrong-edge-token"},
        {"X-Edge-Service-Token": settings.edge_service_token},
    ],
)
def test_edge_token_required(url, headers):
    response = client.post(url, json={}, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_internal_routes_do_not_accept_jwt(auth_headers):
    response = client.post(
        VALIDATE_URL, json={"key": "linx_live_invalid"}, headers=auth_headers
    )

    assert response.status_code == 401
