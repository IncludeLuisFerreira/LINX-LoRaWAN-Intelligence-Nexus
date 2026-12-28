"""Rotas JWT de configuração de webhooks (#367).

Cobrem o contrato usado pelo card de webhooks do frontend: segredo apenas na
criação, listagem mascarada, isolamento por app/tenant e exigência de JWT.
O armazenamento agora vive no ``telemetry_edge`` do tenant; o teste usa um
transporte HTTP fake para assertar o encaminhamento ao edge.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.main import app
from control_api.routes import webhooks_jwt

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
EDGE_URL = "http://tenant-edge:8000"


def _app_edge_headers(app_id) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": derive_app_service_token(
            str(app_id), settings.app_service_token_pepper
        ),
        "X-Linx-App-Id": str(app_id),
    }


client = TestClient(app)


class FakeEdge:
    """Simula as rotas ``/internal/v1/webhooks`` do edge do tenant."""

    def __init__(self) -> None:
        self.endpoints: dict[str, dict] = {}
        self.deliveries: list[dict] = []
        self.requests: list[httpx.Request] = []
        self.error: Exception | None = None
        self.fail_status: int | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.fail_status is not None:
            return httpx.Response(self.fail_status, json={"detail": "boom"})

        app_id = request.headers.get("X-Linx-App-Id")
        parts = request.url.path.strip("/").split("/")
        if request.method == "POST" and parts == [
            "internal",
            "v1",
            "webhooks",
        ]:
            return self._create(request, app_id)
        if request.method == "GET" and parts == [
            "internal",
            "v1",
            "webhooks",
        ]:
            return self._list(request, app_id)
        if len(parts) == 4 and parts[2] == "webhooks":
            webhook_id = parts[3]
            if request.method == "PATCH":
                return self._patch(request, app_id, webhook_id)
            if request.method == "DELETE":
                return self._delete(app_id, webhook_id)
        if (
            len(parts) == 5
            and parts[2] == "webhooks"
            and parts[4] == "deliveries"
            and request.method == "GET"
        ):
            return self._deliveries(request, app_id, parts[3])
        if (
            len(parts) == 5
            and parts[2] == "webhooks"
            and parts[4] == "rotate-secret"
            and request.method == "POST"
        ):
            return self._rotate(app_id, parts[3])
        return httpx.Response(404, json={"detail": "Not found"})

    def _rotate(self, app_id, webhook_id):
        endpoint = self._find(app_id, webhook_id)
        if endpoint is None:
            return httpx.Response(404, json={"detail": "Webhook not found!"})
        now = datetime.now(timezone.utc)
        endpoint["updated_at"] = now
        return httpx.Response(
            200,
            json={
                **self._public(endpoint, include_secret=True),
                "secret": "whsec_rotated",
                "previous_secret_expires_at": now.isoformat(),
            },
            headers={"Cache-Control": "no-store"},
        )

    def _create(self, request, app_id):
        payload = json.loads(request.content or b"{}")
        now = datetime.now(timezone.utc)
        secret = secrets.token_urlsafe(32)
        endpoint = {
            "id": str(uuid4()),
            "application_id": app_id,
            "url": payload["url"],
            "events": payload.get("events", ["up"]),
            "enabled": payload.get("enabled", True),
            "created_at": now,
            "updated_at": now,
            "_secret": secret.encode("utf-8"),
        }
        self.endpoints[endpoint["id"]] = endpoint
        return httpx.Response(
            201, json=self._public(endpoint, include_secret=True)
        )

    def _list(self, request, app_id):
        skip = int(request.url.params.get("skip", 0))
        limit = int(request.url.params.get("limit", 100))
        items = [
            endpoint
            for endpoint in self.endpoints.values()
            if endpoint["application_id"] == app_id
        ]
        items.sort(key=lambda item: (item["created_at"], item["id"]))
        end = skip + limit
        return httpx.Response(
            200,
            json=[self._public(endpoint) for endpoint in items[skip:end]],
        )

    def _find(self, app_id, webhook_id):
        endpoint = self.endpoints.get(webhook_id)
        if endpoint is None or endpoint["application_id"] != app_id:
            return None
        return endpoint

    def _patch(self, request, app_id, webhook_id):
        endpoint = self._find(app_id, webhook_id)
        if endpoint is None:
            return httpx.Response(404, json={"detail": "Webhook not found!"})
        payload = json.loads(request.content or b"{}")
        for key in ("url", "events", "enabled"):
            if key in payload:
                endpoint[key] = payload[key]
        endpoint["updated_at"] = datetime.now(timezone.utc)
        return httpx.Response(200, json=self._public(endpoint))

    def _delete(self, app_id, webhook_id):
        if self._find(app_id, webhook_id) is None:
            return httpx.Response(404, json={"detail": "Webhook not found!"})
        self.endpoints.pop(webhook_id)
        return httpx.Response(204)

    def _deliveries(self, request, app_id, webhook_id):
        if self._find(app_id, webhook_id) is None:
            return httpx.Response(404, json={"detail": "Webhook not found!"})
        skip = int(request.url.params.get("skip", 0))
        limit = int(request.url.params.get("limit", 100))
        items = [
            delivery
            for delivery in self.deliveries
            if delivery["webhook_id"] == webhook_id
            and delivery["application_id"] == app_id
        ]
        items.sort(key=lambda item: item["id"], reverse=True)
        end = skip + limit
        return httpx.Response(
            200,
            json=[self._public_delivery(item) for item in items[skip:end]],
        )

    def add_delivery(self, *, webhook_id, application_id, **overrides):
        now = datetime.now(timezone.utc)
        delivery = {
            "id": len(self.deliveries) + 1,
            "webhook_id": webhook_id,
            "application_id": application_id,
            "event_id": str(uuid4()),
            "event_type": "up",
            "status": "success",
            "attempts": 1,
            "last_status_code": 200,
            "last_error": None,
            "next_attempt_at": None,
            "created_at": now,
            "completed_at": now,
        }
        delivery.update(overrides)
        self.deliveries.append(delivery)
        return delivery

    @staticmethod
    def _public(endpoint, *, include_secret=False):
        data = {
            "id": endpoint["id"],
            "application_id": endpoint["application_id"],
            "url": endpoint["url"],
            "events": endpoint["events"],
            "enabled": endpoint["enabled"],
            "created_at": endpoint["created_at"].isoformat(),
            "updated_at": endpoint["updated_at"].isoformat(),
        }
        if include_secret:
            data["secret"] = endpoint["_secret"].decode("utf-8")
        return data

    @staticmethod
    def _public_delivery(delivery):
        data = dict(delivery)
        for key in ("created_at", "completed_at", "next_attempt_at"):
            if data[key] is not None:
                data[key] = data[key].isoformat()
        return data


@pytest.fixture
def edge(monkeypatch) -> FakeEdge:
    fake = FakeEdge()
    monkeypatch.setattr(
        webhooks_jwt,
        "_get_edge_client",
        lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


def _tenant_app(
    db: Session,
    name: str = "ACME",
    *,
    edge_url: str | None = EDGE_URL,
) -> tuple[Tenant, Application]:
    tenant = Tenant(id=uuid4(), name=name)
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db.add_all([tenant, application])
    db.commit()
    if edge_url is not None:
        db.add(
            ApplicationInstance(
                app_id=application.id,
                telemetry_edge_url=edge_url,
            )
        )
        db.commit()
    return tenant, application


def _headers(
    jwt_private_key: str,
    *,
    tenant_id=None,
    admin: bool = False,
    read: bool = False,
    write: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    permissions: list[str] = []
    if tenant_id is not None:
        if read:
            permissions.append(f"tenant:{tenant_id}:read")
        if write:
            permissions.append(f"tenant:{tenant_id}:admin")
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "access",
            "is_admin": admin,
            "permissions": permissions,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _path(tenant: Tenant, application: Application) -> str:
    return (
        f"/api/v1/tenant/{tenant.id}/applications/"
        f"{application.id}/webhooks"
    )


def _create(client_, headers, tenant, application, **overrides):
    payload = {"url": "https://example.com/hook", "events": ["up"]}
    payload.update(overrides)
    response = client_.post(
        _path(tenant, application), headers=headers, json=payload
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_returns_secret_only_once(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)

    created = _create(client, headers, tenant, application)

    assert created["url"] == "https://example.com/hook"
    assert created["events"] == ["up"]
    assert created["enabled"] is True
    assert created["application_id"] == str(application.id)
    assert created["secret"]

    listed = client.get(_path(tenant, application), headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert "secret" not in listed.json()[0]


def test_list_masks_secret(edge, db_session: Session, jwt_private_key: str):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)
    _create(client, headers, tenant, application)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert "secret" not in body[0]
    assert set(body[0]) == {
        "id",
        "application_id",
        "url",
        "events",
        "enabled",
        "created_at",
        "updated_at",
    }


def test_member_cannot_create_but_can_list(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    member = _headers(jwt_private_key, tenant_id=tenant.id, read=True)

    denied = client.post(
        _path(tenant, application),
        headers=member,
        json={"url": "https://example.com/hook", "events": ["up"]},
    )
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Tenant admin privileges required"}

    listed = client.get(_path(tenant, application), headers=member)
    assert listed.status_code == 200
    assert [request.method for request in edge.requests] == ["GET"]


def test_app_from_other_tenant_is_404(
    edge, db_session: Session, jwt_private_key: str
):
    tenant_a, _application_a = _tenant_app(db_session, "Tenant A")
    _tenant_b, application_b = _tenant_app(db_session, "Tenant B")
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant_a, application_b), headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
    assert edge.requests == []


def test_patch_updates_fields_and_preserves_secret(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)
    created = _create(client, headers, tenant, application)

    response = client.patch(
        f"{_path(tenant, application)}/{created['id']}",
        headers=headers,
        json={"url": "https://example.com/new", "enabled": False},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["url"] == "https://example.com/new"
    assert body["enabled"] is False
    assert "secret" not in body

    endpoint = edge.endpoints[created["id"]]
    assert endpoint["_secret"] == created["secret"].encode("utf-8")


def test_webhook_from_other_app_is_404(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application_a = _tenant_app(db_session)
    application_b = Application(id=uuid4(), tenant_id=tenant.id, name="Outra")
    db_session.add(application_b)
    db_session.add(
        ApplicationInstance(
            app_id=application_b.id, telemetry_edge_url=EDGE_URL
        )
    )
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)
    created = _create(client, headers, tenant, application_a)

    targets = (
        ("patch", ""),
        ("delete", ""),
        ("get", "/deliveries"),
    )
    for method, suffix in targets:
        kwargs = {"json": {"enabled": False}} if method == "patch" else {}
        response = getattr(client, method)(
            f"{_path(tenant, application_b)}/{created['id']}{suffix}",
            headers=headers,
            **kwargs,
        )
        assert response.status_code == 404, method
        assert response.json() == {"detail": "Webhook not found!"}


def test_deliveries_isolated_by_app(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application_a = _tenant_app(db_session)
    application_b = Application(id=uuid4(), tenant_id=tenant.id, name="Outra")
    db_session.add(application_b)
    db_session.add(
        ApplicationInstance(
            app_id=application_b.id, telemetry_edge_url=EDGE_URL
        )
    )
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)

    hook_a = _create(client, headers, tenant, application_a)
    hook_b = _create(client, headers, tenant, application_b)

    edge.add_delivery(
        webhook_id=hook_a["id"], application_id=str(application_a.id)
    )
    edge.add_delivery(
        webhook_id=hook_b["id"], application_id=str(application_b.id)
    )

    response = client.get(
        f"{_path(tenant, application_a)}/{hook_a['id']}/deliveries",
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["webhook_id"] == hook_a["id"]
    assert body[0]["application_id"] == str(application_a.id)


def test_jwt_is_required(edge, db_session: Session, jwt_private_key: str):
    tenant, application = _tenant_app(db_session)

    missing = client.get(_path(tenant, application))
    assert missing.status_code == 401

    service_token = client.get(
        _path(tenant, application),
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert service_token.status_code == 401
    assert edge.requests == []


def test_proxy_forwards_crud_and_deliveries_to_tenant_edge(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)

    created = _create(client, headers, tenant, application)
    webhook_id = created["id"]

    listed = client.get(
        _path(tenant, application),
        headers=headers,
        params={"skip": 0, "limit": 100},
    )
    assert listed.status_code == 200

    patched = client.patch(
        f"{_path(tenant, application)}/{webhook_id}",
        headers=headers,
        json={"enabled": False},
    )
    assert patched.status_code == 200

    deliveries = client.get(
        f"{_path(tenant, application)}/{webhook_id}/deliveries",
        headers=headers,
        params={"skip": 0, "limit": 100},
    )
    assert deliveries.status_code == 200

    deleted = client.delete(
        f"{_path(tenant, application)}/{webhook_id}", headers=headers
    )
    assert deleted.status_code == 204

    assert [request.method for request in edge.requests] == [
        "POST",
        "GET",
        "PATCH",
        "GET",
        "DELETE",
    ]
    assert [request.url.path for request in edge.requests] == [
        "/internal/v1/webhooks",
        "/internal/v1/webhooks",
        f"/internal/v1/webhooks/{webhook_id}",
        f"/internal/v1/webhooks/{webhook_id}/deliveries",
        f"/internal/v1/webhooks/{webhook_id}",
    ]
    for request in edge.requests:
        assert str(request.url).startswith(f"{EDGE_URL}/internal/v1/webhooks")
        assert request.headers["X-Edge-Service-Token"] == (
            derive_app_service_token(
                str(application.id), settings.app_service_token_pepper
            )
        )
        assert request.headers["X-Linx-App-Id"] == str(application.id)

    assert dict(edge.requests[1].url.params) == {"skip": "0", "limit": "100"}
    assert dict(edge.requests[3].url.params) == {"skip": "0", "limit": "100"}
    assert json.loads(edge.requests[2].content) == {"enabled": False}


def test_proxy_uses_application_tenant_edge_url(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(
        db_session, edge_url="http://edge-app-a.internal:9000/"
    )
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 200
    assert edge.requests[0].url.host == "edge-app-a.internal"
    assert edge.requests[0].url.port == 9000
    assert edge.requests[0].url.path == "/internal/v1/webhooks"


def test_missing_telemetry_edge_url_returns_503(
    edge, db_session: Session, jwt_private_key: str, monkeypatch
):
    monkeypatch.setattr(settings, "telemetry_edge_url_template", "")
    tenant, application = _tenant_app(db_session, edge_url=None)
    headers = _headers(jwt_private_key, admin=True)

    listed = client.get(_path(tenant, application), headers=headers)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"url": "https://example.com/hook"},
    )

    assert listed.status_code == 503
    assert listed.json() == {
        "detail": "Telemetry edge not configured for application"
    }
    assert created.status_code == 503
    assert edge.requests == []


def test_null_telemetry_edge_url_returns_503(
    edge, db_session: Session, jwt_private_key: str, monkeypatch
):
    monkeypatch.setattr(settings, "telemetry_edge_url_template", "")
    tenant, application = _tenant_app(db_session, edge_url=None)
    db_session.add(
        ApplicationInstance(app_id=application.id, telemetry_edge_url=None)
    )
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 503
    assert edge.requests == []


def test_null_telemetry_edge_url_uses_deterministic_template(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session, edge_url=None)
    db_session.add(
        ApplicationInstance(app_id=application.id, telemetry_edge_url=None)
    )
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 200
    assert edge.requests[0].url.host == f"telemetry-edge-{application.id}"
    assert edge.requests[0].url.port == 8000
    assert edge.requests[0].url.path == "/internal/v1/webhooks"


def test_edge_network_error_returns_502(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    edge.error = httpx.ConnectError("offline")
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry edge unavailable"}


def test_edge_internal_error_returns_502(
    edge, db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    edge.fail_status = 500
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry edge error"}


def test_internal_telemetry_edge_url_for_service(edge, db_session: Session):
    tenant, application = _tenant_app(
        db_session, edge_url="http://edge-tenant:8080"
    )
    url = f"/internal/v1/applications/{application.id}/telemetry-edge-url"

    response = client.get(
        url,
        headers=_app_edge_headers(application.id),
    )

    assert response.status_code == 200
    assert response.json() == {"telemetry_edge_url": "http://edge-tenant:8080"}

    missing = client.get(url)
    assert missing.status_code == 401


def test_internal_telemetry_edge_url_rejects_other_app_header(
    edge, db_session: Session
):
    _tenant, application = _tenant_app(db_session)
    url = f"/internal/v1/applications/{application.id}/telemetry-edge-url"

    mismatch = client.get(
        url,
        headers=_app_edge_headers(uuid4()),
    )

    assert mismatch.status_code == 404


def test_internal_telemetry_edge_url_503_when_not_configured(
    edge, db_session: Session, monkeypatch
):
    monkeypatch.setattr(settings, "telemetry_edge_url_template", "")
    _tenant, application = _tenant_app(db_session, edge_url=None)
    url = f"/internal/v1/applications/{application.id}/telemetry-edge-url"

    response = client.get(url, headers=_app_edge_headers(application.id))

    assert response.status_code == 503
