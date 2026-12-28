"""Suporte comum aos testes das rotas externas internas (#367).

As rotas ``/internal/v1/apps/...`` recebem identidade do edge via headers; os
testes criam credenciais reais com ``ApiCredentialService`` e reaproveitam o
isolamento transacional do fixture ``db_session``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.main import app
from control_api.services.api_credential_service import ApiCredentialService
from tests.fakes import FakeChirpStackClient

PROFILE_ID = "11111111-1111-4111-8111-111111111111"


def edge_token_for(app_id: uuid.UUID | str) -> str:
    return derive_app_service_token(
        str(app_id), settings.app_service_token_pepper
    )


client = TestClient(app)


class ExternalContext:
    def __init__(
        self,
        db: Session,
        chirpstack: FakeChirpStackClient,
        service: ApiCredentialService,
        application: Application,
        tenant: Tenant,
    ) -> None:
        self.db = db
        self.chirpstack = chirpstack
        self.service = service
        self.application = application
        self.tenant = tenant

    def credential(
        self,
        scopes: list[str],
        *,
        application: Application | None = None,
        expires_at: datetime | None = None,
    ):
        credential, _ = self.service.create(
            self.db,
            application_id=(application or self.application).id,
            name="Integração",
            scopes=list(scopes),
            expires_at=expires_at,
            created_by=None,
        )
        return credential

    def headers(
        self,
        credential,
        *,
        app_id: uuid.UUID | None = None,
        **overrides: str,
    ) -> dict[str, str]:
        resolved_app_id = app_id or credential.application_id
        headers = {
            "X-Edge-Service-Token": edge_token_for(resolved_app_id),
            "X-Linx-Credential-Id": str(credential.id),
            "X-Linx-App-Id": str(resolved_app_id),
            "X-Linx-Request-Id": str(uuid.uuid4()),
            "X-Linx-Client-IP": "203.0.113.10",
        }
        headers.update(overrides)
        return headers

    def create_app(self, name: str = "Outra App") -> Application:
        tenant = Tenant(id=uuid.uuid4(), name=f"tenant-{uuid.uuid4()}")
        application = Application(
            id=uuid.uuid4(), tenant_id=tenant.id, name=name
        )
        self.db.add_all([tenant, application])
        self.db.commit()
        return application
