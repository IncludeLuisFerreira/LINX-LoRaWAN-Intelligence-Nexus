import uuid
from datetime import datetime, timezone

import linx_shared.models  # noqa: F401
from linx_shared.db.base_class import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

rule_notification_contact = Table(
    "rule_notification_contact",
    Base.metadata,
    Column(
        "rule_id",
        UUID(as_uuid=True),
        ForeignKey("rule.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "contact_id",
        UUID(as_uuid=True),
        ForeignKey("notification_contact.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class NotificationContact(Base):
    __tablename__ = "notification_contact"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    value: Mapped[str] = mapped_column(String(254), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint(
            "application_id",
            "channel",
            "value",
            name="uq_notification_contact_app_channel_value",
        ),
        CheckConstraint(
            "channel IN ('email', 'telegram')",
            name="ck_notification_contact_channel",
        ),
    )


class Rule(Base):
    __tablename__ = "rule"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
    )
    sensor_field: Mapped[str] = mapped_column(String(100), nullable=False)
    operator: Mapped[str] = mapped_column(String(2), nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    action_type: Mapped[str] = mapped_column(String(20), nullable=False)
    sync_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    sync_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_sync_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    next_sync_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(
            "operator IN ('>', '<', '==', '!=')",
            name="ck_rule_operator",
        ),
        CheckConstraint(
            "action_type IN ('downlink', 'telegram', 'email')",
            name="ck_rule_action_type",
        ),
        CheckConstraint(
            "sync_status IN ('pending', 'synced', 'failed')",
            name="ck_rule_sync_status",
        ),
    )

    notification_contacts: Mapped[list["NotificationContact"]] = relationship(
        secondary=rule_notification_contact,
    )


class RuleDeletion(Base):
    """Outbox de exclusões de regra a replicar ao agente do tenant (#418).

    A regra é removida do control_api na hora, mas o agente remoto pode estar
    offline. A exclusão remota fica registrada aqui para o worker de sync
    tentar novamente, evitando que a regra "fantasma" sobreviva no tenant.

    ``rule_id`` não é FK: quando esta linha é criada a regra já pode ter sido
    apagada (e o histórico de alertas cai por cascade).
    """

    __tablename__ = "rule_deletion"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class Alert(Base):
    __tablename__ = "alert"

    # ``id`` é a chave de idempotência do ``ReportViolation`` (gRPC): a
    # ingestão sempre informa ``id=violation_id`` para deduplicar retries. O
    # ``default`` existe apenas como conveniência para inserções sem id
    # explícito (ex.: testes); a produção não pode depender dele.
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rule.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dev_eui: Mapped[str] = mapped_column(String(16), nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        default=lambda: datetime.now(timezone.utc),
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    notified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )


class DownlinkQueue(Base):
    """Fila de downlinks para dispositivos LoRaWAN."""

    __tablename__ = "downlink_queue"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    network_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("network_connections.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="chirpstack",
        server_default="chirpstack",
    )
    claim_token: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    dev_eui: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )
    payload: Mapped[bytes] = mapped_column(
        LargeBinary,
        nullable=False,
    )
    f_port: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    confirmed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed')",
            name="ck_downlink_queue_status",
        ),
        Index(
            "ix_downlink_queue_status_scheduled_at",
            "status",
            "scheduled_at",
        ),
    )


class AuditLog(Base):
    """Trilha de auditoria das mutações do plano de controlo (#450).

    ``tenant_id`` não é FK: o histórico sobrevive ao teardown do tenant.
    ``delta`` guarda apenas campos mínimos e é sanitizado antes da escrita.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    delta: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('user', 'service', 'edge', 'system')",
            name="ck_audit_log_actor_type",
        ),
        Index(
            "ix_audit_log_tenant_created_at_id",
            "tenant_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_audit_log_resource",
            "resource_type",
            "resource_id",
        ),
        Index("ix_audit_log_request_id", "request_id"),
        Index("ix_audit_log_created_at_id", "created_at", "id"),
    )


class CredentialRotationState(Base):
    """Estado de rotação gradual de uma credencial derivada por aplicação.

    Guarda apenas números de versão e timestamps — nunca segredos. O índice
    único parcial garante no máximo uma rotação não terminal por
    ``(app_id, credential_type)``, bloqueando ``start`` concorrente durante
    ``active``/``grace``/``rolled_back``. ``retired`` é terminal e só é
    alcançado via ``purge``.
    """

    __tablename__ = "credential_rotation_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    app_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    credential_type: Mapped[str] = mapped_column(String(32), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    grace_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(
            "credential_type IN ('rabbitmq', 'mqtt', 'app_service_token')",
            name="ck_credential_rotation_type",
        ),
        CheckConstraint(
            "status IN ('active', 'grace', 'rolled_back', 'retired')",
            name="ck_credential_rotation_status",
        ),
        CheckConstraint(
            "current_version >= 1",
            name="ck_credential_rotation_current_version",
        ),
        CheckConstraint(
            "previous_version IS NULL OR previous_version >= 1",
            name="ck_credential_rotation_previous_version",
        ),
        Index(
            "uq_credential_rotation_non_terminal",
            "app_id",
            "credential_type",
            unique=True,
            postgresql_where=text(
                "status IN ('active', 'grace', 'rolled_back')"
            ),
            sqlite_where=text("status IN ('active', 'grace', 'rolled_back')"),
        ),
        Index(
            "ix_credential_rotation_app_type_status",
            "app_id",
            "credential_type",
            "status",
        ),
    )


class OnboardingIdempotency(Base):
    """Registro de idempotência do onboarding self-service (#458).

    A chave é escopada por ``(tenant_id, endpoint, idempotency_key)``.
    ``request_hash`` detecta corpo divergente na reutilização da chave e
    ``response_body`` guarda a resposta sanitizada (sem tokens/segredos).
    """

    __tablename__ = "onboarding_idempotency"

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
    )
    scope_key: Mapped[str] = mapped_column(String(128), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "scope_key",
            "endpoint",
            "idempotency_key",
            name="uq_onboarding_idempotency_scope",
        ),
        Index(
            "ix_onboarding_idempotency_tenant_created",
            "tenant_id",
            "created_at",
        ),
    )


class GatewayInventory(Base):
    """Inventário operacional local de gateways compartilhados (#459).

    ``gateway_id`` é a chave natural de 16 hex minúsculos do ChirpStack, sem
    FK para o banco do Network Server. A frequência/região/capacidade são
    metadados locais da operação; status e última atividade vêm do ChirpStack
    em tempo de leitura.
    """

    __tablename__ = "gateway_inventory"

    gateway_id: Mapped[str] = mapped_column(
        String(16),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    location: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
        server_default="",
    )
    region: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="",
        server_default="",
    )
    frequency: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="",
        server_default="",
    )
    max_clients: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    max_devices: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(
            "gateway_id ~ '^[0-9a-f]{16}$'",
            name="ck_gateway_inventory_gateway_id_format",
        ),
        CheckConstraint(
            "max_clients >= 0",
            name="ck_gateway_inventory_max_clients_non_negative",
        ),
        CheckConstraint(
            "max_devices >= 0",
            name="ck_gateway_inventory_max_devices_non_negative",
        ),
        Index("ix_gateway_inventory_region", "region"),
        Index("ix_gateway_inventory_frequency", "frequency"),
    )
