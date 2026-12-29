"""Onboarding self-service de cliente SaaS ou Infra/headless (#458).

Fornece um único fluxo autenticado (owner JWT do tenant ou ``X-Service-Token``
ops) para registrar modalidade/plano, provisionar aplicação, credenciais de API
com escopos, job de provisionamento e, opcionalmente, conexão southbound com
token de ingestão exibido uma única vez.

Garantias:
- idempotência escopada por ``(tenant_id, endpoint, Idempotency-Key)`` via
  advisory lock; replay devolve a resposta sanitizada (sem segredos) e corpo
  divergente responde ``409``;
- atomicidade lógica com compensação de recursos externos parciais
  (ChirpStack/RabbitMQ/Mosquitto) em falha de banco/serviço;
- auditoria sem tokens/segredos (o sanitizador do audit_service é a última
  barreira; aqui nem os segredos são colocados no delta);
- quotas do plano semeadas apenas para limites positivos; features SaaS
  indisponíveis em ``infra`` são bloqueadas por feature gate, não por zeros.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import HTTPException, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4, ensure_uuid_v4
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_APPLICATIONS,
    QUOTA_CONTAINERS,
    TenantQuota,
)
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.plan_catalog import (
    DEFAULT_MODALITY,
    DEFAULT_PLAN,
    normalize_modality,
    normalize_plan,
    quota_seed_for_plan,
)
from linx_shared.schemas.application import ApplicationResponse
from linx_shared.schemas.network_connection import (
    NetworkConnectionCreate,
    NetworkConnectionResponse,
)
from linx_shared.schemas.tenant import TenantResponse
from linx_shared.security.secrets import validate_scopes
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.jobs import create_provisioning_job
from control_api.models import OnboardingIdempotency
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.routes.application import (
    _delete_application_best_effort,
    _delete_tenant_user_best_effort,
    _provision_mqtt_tenant,
    _provision_rabbit_tenant,
)
from control_api.services.api_credential_service import ApiCredentialError
from control_api.services.audit_service import (
    Actor,
    actor_from_principal,
    record_audit,
)

logger = logging.getLogger(__name__)

ONBOARDING_ENDPOINT = "POST /api/v1/onboarding/infra"
DEFAULT_CREDENTIAL_SCOPES = ("apps:read", "telemetry:read")
MAX_IDEMPOTENCY_KEY_LENGTH = 128


class OnboardingTenantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=100)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class OnboardingApplicationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=100)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class OnboardingCredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="default", min_length=1, max_length=100)
    scopes: list[str] = Field(
        default_factory=lambda: list(DEFAULT_CREDENTIAL_SCOPES)
    )
    expires_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("scopes must not be empty")
        try:
            validate_scopes(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        return value


class OnboardingCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # ``tenant`` cria um tenant novo (fluxo Gate 1); ``tenant_id`` reutiliza
    # um tenant existente cujo principal precise de acesso owner/admin.
    tenant: OnboardingTenantInput | None = None
    tenant_id: UUID4 | None = None
    modality: Literal["saas", "infra"] | None = None
    plan: Literal["free", "standard", "pro"] | None = None
    application: OnboardingApplicationInput
    credential: OnboardingCredentialInput | None = None
    credentials: list[OnboardingCredentialInput] | None = None
    network_connection: NetworkConnectionCreate | None = None

    @model_validator(mode="after")
    def _resolve_credentials(self) -> "OnboardingCreateRequest":
        if self.credential is not None and self.credentials is not None:
            raise ValueError("send either credential or credentials, not both")
        if self.credentials is not None and not self.credentials:
            raise ValueError("credentials must not be empty")
        if self.tenant is not None and self.tenant_id is not None:
            raise ValueError("send either tenant or tenant_id, not both")
        if self.tenant is None and self.tenant_id is None:
            raise ValueError(
                "send tenant (new tenant) or tenant_id (existing)"
            )
        return self

    def resolved_credentials(self) -> list[OnboardingCredentialInput]:
        if self.credentials is not None:
            return list(self.credentials)
        if self.credential is not None:
            return [self.credential]
        return [OnboardingCredentialInput()]


class OnboardingCredentialResponse(BaseModel):
    id: UUID4
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: datetime | None = None
    created_at: datetime
    api_key: str | None = None


class OnboardingEndpoints(BaseModel):
    api_base_url: str
    app_url: str
    telemetry_url: str
    stream_url: str
    webhooks_url: str
    ingest_url: str | None = None


class OnboardingResponse(BaseModel):
    tenant_id: UUID4
    tenant: TenantResponse
    modality: Literal["saas", "infra"]
    plan: Literal["free", "standard", "pro"]
    application: ApplicationResponse
    job_id: UUID4
    job_status: str
    credential: OnboardingCredentialResponse | None = None
    credentials: list[OnboardingCredentialResponse]
    network_connection: NetworkConnectionResponse | None = None
    endpoints: OnboardingEndpoints


def request_fingerprint(payload: OnboardingCreateRequest) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _actor_scope(principal: dict[str, Any] | None) -> str:
    if principal is None:
        return "service"
    subject = principal.get("sub")
    return f"user:{subject}" if subject else "jwt"


def _advisory_lock_scope(
    scope_key: str, endpoint: str, idempotency_key: str
) -> str:
    return f"onboarding:{scope_key}:{endpoint}:{idempotency_key}"


def _acquire_advisory_lock(
    db: Session, scope_key: str, endpoint: str, idempotency_key: str
) -> None:
    scope = _advisory_lock_scope(scope_key, endpoint, idempotency_key)
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(scope, 0)))
    )


def _load_existing_idempotency(
    db: Session,
    scope_key: str,
    endpoint: str,
    idempotency_key: str,
    request_hash: str,
) -> OnboardingResponse | None:
    row = db.scalar(
        select(OnboardingIdempotency).where(
            OnboardingIdempotency.scope_key == scope_key,
            OnboardingIdempotency.endpoint == endpoint,
            OnboardingIdempotency.idempotency_key == idempotency_key,
        )
    )
    if row is None:
        return None
    if row.request_hash != request_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Idempotency-Key was already used with a different request "
                "body"
            ),
        )
    return OnboardingResponse.model_validate(row.response_body)


def _seed_plan_quotas(db: Session, tenant_id: UUID, plan: str) -> None:
    existing = set(
        db.scalars(
            select(TenantQuota.resource).where(
                TenantQuota.tenant_id == tenant_id
            )
        ).all()
    )
    for resource, limit in quota_seed_for_plan(plan).items():
        if resource in existing:
            continue
        db.add(
            TenantQuota(
                tenant_id=tenant_id,
                resource=resource,
                limit=int(limit),
            )
        )
    db.flush()


def _compensate_external(
    *,
    db: Session,
    chirpstack: ChirpStackClient,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
    app_id: str | None,
) -> None:
    if app_id is None:
        return
    try:
        _delete_tenant_user_best_effort(rabbitmq, mqtt_admin, app_id, db=db)
    except Exception:  # noqa: BLE001 - compensação best-effort
        logger.warning(
            "onboarding compensation failed for tenant users app=%s",
            app_id,
            exc_info=True,
        )
    _delete_application_best_effort(chirpstack, app_id)


def _delete_tenant_best_effort(
    chirpstack: ChirpStackClient, tenant_id: str
) -> None:
    try:
        chirpstack.delete_tenant(tenant_id)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete tenant %s in ChirpStack; continuing",
            tenant_id,
        )


def _endpoints_for(
    app_id: UUID, connection: Any | None
) -> OnboardingEndpoints:
    base = "/api/v1/ext/v1/apps/{app_id}".format(app_id=app_id)
    ingest_url = None
    if connection is not None:
        ingest_url = (
            f"/api/v1/ingest/v1/{connection.provider_type}/" f"{connection.id}"
        )
    return OnboardingEndpoints(
        api_base_url="/api/v1/ext/v1",
        app_url=base,
        telemetry_url=f"{base}/telemetry",
        stream_url=f"{base}/stream",
        webhooks_url=f"{base}/webhooks",
        ingest_url=ingest_url,
    )


def _raise_for_quota_or_http(exc: Exception) -> None:
    if isinstance(exc, HTTPException):
        raise exc
    raise exc


def onboard_tenant(
    *,
    db: Session,
    payload: OnboardingCreateRequest,
    idempotency_key: str,
    principal: dict[str, Any] | None,
    chirpstack: ChirpStackClient,
    rabbitmq: RabbitMQClient,
    mqtt_admin: MqttAdminClient | None,
) -> OnboardingResponse:
    """Executa onboarding atómico/idempotente de tenant + aplicação.

    Se ``payload.tenant`` vier preenchido, cria também o tenant no ChirpStack
    e no banco. Se ``payload.tenant_id`` vier preenchido, reutiliza o tenant
    existente (exigindo owner/admin ou service token).
    """
    cleaned_key = (idempotency_key or "").strip()
    if not cleaned_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    if len(cleaned_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Idempotency-Key must be at most "
                f"{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
            ),
        )

    request_hash = request_fingerprint(payload)
    endpoint = ONBOARDING_ENDPOINT
    credentials_input = payload.resolved_credentials()

    existing_tenant: Tenant | None = None
    if payload.tenant_id is not None:
        existing_tenant = db.get(Tenant, payload.tenant_id)
        if existing_tenant is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant not found!",
            )
        ensure_tenant_access(principal, existing_tenant.id, write=True)
        creating_tenant = False
        scope_key = str(existing_tenant.id)
    else:
        creating_tenant = True
        scope_key = _actor_scope(principal)

    _acquire_advisory_lock(db, scope_key, endpoint, cleaned_key)
    existing = _load_existing_idempotency(
        db, scope_key, endpoint, cleaned_key, request_hash
    )
    if existing is not None:
        return existing

    modality = normalize_modality(
        payload.modality
        or (existing_tenant.modality if existing_tenant else "infra")
        or DEFAULT_MODALITY
    )
    if modality is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="modality must be saas or infra",
        )
    plan = normalize_plan(
        payload.plan
        or (existing_tenant.plan if existing_tenant else DEFAULT_PLAN)
        or DEFAULT_PLAN
    )
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="plan must be free, standard or pro",
        )

    # Valida escopos/expiração antes de tocar serviços externos ou banco.
    from control_api.services.api_credential_service import (
        ApiCredentialService as _ApiCredentialService,
    )

    credential_service = _ApiCredentialService()
    for item in credentials_input:
        try:
            validate_scopes(item.scopes)
            if item.expires_at is not None:
                expires = item.expires_at
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires <= datetime.now(timezone.utc):
                    raise ApiCredentialError(
                        "expires_at must be in the future"
                    )
        except (ValueError, ApiCredentialError) as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from None

    from control_api.services.quota import enforce_tenant_quotas

    external_app_id: str | None = None
    created_external_tenant_id: str | None = None
    tenant = existing_tenant

    def compensate() -> None:
        nonlocal external_app_id, created_external_tenant_id
        if external_app_id is not None:
            _compensate_external(
                db=db,
                chirpstack=chirpstack,
                rabbitmq=rabbitmq,
                mqtt_admin=mqtt_admin,
                app_id=external_app_id,
            )
            external_app_id = None
        if created_external_tenant_id is not None:
            _delete_tenant_best_effort(chirpstack, created_external_tenant_id)
            created_external_tenant_id = None

    try:
        if creating_tenant:
            assert payload.tenant is not None
            try:
                created_external_tenant_id = chirpstack.create_tenant(
                    payload.tenant.name, payload.tenant.description
                )
            except ExternalServiceError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=(
                        "Failed to create tenant in ChirpStack: "
                        f"{exc.message}"
                    ),
                ) from exc
            try:
                tenant_uuid = ensure_uuid_v4(created_external_tenant_id)
            except ValueError:
                raw_tenant_id = created_external_tenant_id
                _delete_tenant_best_effort(chirpstack, raw_tenant_id)
                created_external_tenant_id = None
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=(
                        "ChirpStack returned invalid tenant ID: "
                        f"{raw_tenant_id}"
                    ),
                ) from None

            tenant = Tenant(
                id=tenant_uuid,
                name=payload.tenant.name,
                description=payload.tenant.description,
                modality=modality,
                plan=plan,
                tags={"plan": plan},
            )
            db.add(tenant)
            owner_user_id: UUID | None = None
            if principal is not None:
                try:
                    owner_user_id = UUID(str(principal.get("sub")))
                except (TypeError, ValueError):
                    owner_user_id = None
            if (
                owner_user_id is not None
                and db.get(User, owner_user_id) is not None
            ):
                db.add(
                    TenantUser(
                        tenant_id=tenant.id,
                        user_id=owner_user_id,
                        is_admin=True,
                    )
                )
            db.flush()
        else:
            assert tenant is not None
            tenant.modality = modality
            tenant.plan = plan
            tags = dict(tenant.tags or {})
            tags["plan"] = plan
            tenant.tags = tags

        _seed_plan_quotas(db, tenant.id, plan)

        # Enforcement na mesma transação/lock do tenant; antes de qualquer I/O.
        enforce_tenant_quotas(
            db, tenant.id, (QUOTA_APPLICATIONS, QUOTA_CONTAINERS)
        )

        try:
            external_app_id = chirpstack.create_application(
                str(tenant.id),
                payload.application.name,
                payload.application.description,
            )
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Failed to create application in ChirpStack: "
                    f"{exc.message}"
                ),
            ) from exc
        try:
            application_uuid = ensure_uuid_v4(external_app_id)
        except ValueError:
            raw_external_id = external_app_id
            _delete_application_best_effort(chirpstack, raw_external_id)
            external_app_id = None
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "ChirpStack returned invalid application ID: "
                    f"{raw_external_id}"
                ),
            ) from None

        try:
            _provision_rabbit_tenant(rabbitmq, external_app_id)
        except ExternalServiceError as exc:
            _compensate_external(
                db=db,
                chirpstack=chirpstack,
                rabbitmq=rabbitmq,
                mqtt_admin=mqtt_admin,
                app_id=external_app_id,
            )
            external_app_id = None
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to provision RabbitMQ tenant: {exc.message}",
            ) from exc

        try:
            _provision_mqtt_tenant(mqtt_admin, external_app_id)
        except ExternalServiceError as exc:
            _compensate_external(
                db=db,
                chirpstack=chirpstack,
                rabbitmq=rabbitmq,
                mqtt_admin=mqtt_admin,
                app_id=external_app_id,
            )
            external_app_id = None
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to provision MQTT tenant: {exc.message}",
            ) from exc

        application = Application(
            id=application_uuid,
            tenant_id=tenant.id,
            name=payload.application.name,
            description=payload.application.description,
        )
        db.add(application)
        db.add(
            ApplicationInstance(
                app_id=application.id,
                status="pending",
                telemetry_edge_url=(
                    settings.telemetry_edge_url_for_app(application.id) or None
                ),
            )
        )

        job = create_provisioning_job(
            db,
            tenant.id,
            application.id,
            settings.job_max_attempts,
            commit=False,
        )

        credential_rows: list[tuple[Any, str]] = []
        for item in credentials_input:
            try:
                credential, full_key = credential_service.create_in_session(
                    db,
                    application_id=application.id,
                    name=item.name,
                    scopes=list(item.scopes),
                    expires_at=item.expires_at,
                    created_by=None,
                )
            except ApiCredentialError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=str(exc),
                ) from exc
            credential_rows.append((credential, full_key))

        connection = None
        ingest_token: str | None = None
        if payload.network_connection is not None:
            from control_api.services.network_connection_service import (
                NetworkConnectionError,
                NetworkConnectionService,
            )

            service = NetworkConnectionService()
            try:
                connection, ingest_token = service.create(
                    db,
                    tenant_id=tenant.id,
                    app_id=application.id,
                    payload=payload.network_connection,
                    commit=False,
                )
            except NetworkConnectionError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=str(exc)
                ) from exc

        db.flush()

        credential_responses = [
            OnboardingCredentialResponse(
                id=credential.id,
                name=credential.name,
                key_prefix=credential.key_prefix,
                scopes=list(credential.scopes or []),
                expires_at=credential.expires_at,
                created_at=credential.created_at,
                api_key=None,
            )
            for credential, _ in credential_rows
        ]
        connection_response = None
        if connection is not None:
            from control_api.services.network_connection_service import (
                decrypt_config,
            )

            connection_response = NetworkConnectionResponse.from_connection(
                connection,
                config=decrypt_config(connection),
                ingest_token=None,
            )

        sanitized_response = OnboardingResponse(
            tenant_id=tenant.id,
            tenant=TenantResponse.model_validate(tenant),
            modality=cast(Literal["saas", "infra"], modality),
            plan=cast(Literal["free", "standard", "pro"], plan),
            application=ApplicationResponse.model_validate(application),
            job_id=job.id,
            job_status=job.status,
            credential=(
                credential_responses[0] if credential_responses else None
            ),
            credentials=credential_responses,
            network_connection=connection_response,
            endpoints=_endpoints_for(application.id, connection),
        )
        stored_body = sanitized_response.model_dump(mode="json")
        db.add(
            OnboardingIdempotency(
                tenant_id=tenant.id,
                scope_key=scope_key,
                endpoint=endpoint,
                idempotency_key=cleaned_key,
                request_hash=request_hash,
                response_status=status.HTTP_201_CREATED,
                response_body=stored_body,
            )
        )
        db.commit()
    except HTTPException:
        db.rollback()
        compensate()
        raise
    except (SQLAlchemyError, IntegrityError) as exc:
        db.rollback()
        compensate()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist onboarding!",
        ) from exc
    except Exception:
        db.rollback()
        compensate()
        raise

    # Auditoria em sessão própria, best-effort, sobre a resposta já sanitizada.
    stored = sanitized_response.model_dump(mode="json")
    record_audit(
        tenant_id=tenant.id,
        actor=(
            actor_from_principal(principal)
            if principal is not None
            else Actor("service", "onboarding-ops")
        ),
        action="onboard",
        resource_type="tenant",
        resource_id=tenant.id,
        delta={
            "modality": modality,
            "plan": plan,
            "application_id": stored["application"]["id"],
            "job_id": stored["job_id"],
            "api_ids": [item["id"] for item in stored["credentials"]],
            "scopes": [item["scopes"] for item in stored["credentials"]],
            "network_connection_id": (
                stored["network_connection"]["id"]
                if stored.get("network_connection")
                else None
            ),
            "network_provider_type": (
                stored["network_connection"]["provider_type"]
                if stored.get("network_connection")
                else None
            ),
        },
    )

    # Segredos só existem na primeira resposta.
    first = sanitized_response.model_copy(deep=True)
    for response_item, (_, full_key) in zip(
        first.credentials, credential_rows
    ):
        response_item.api_key = full_key
    if first.credential is not None and first.credentials:
        first.credential = first.credentials[0]
    if connection_response is not None:
        first.network_connection = (
            connection_response.model_copy(deep=True)
            if connection_response is not None
            else None
        )
        first.network_connection.ingest_token = ingest_token
    return first
