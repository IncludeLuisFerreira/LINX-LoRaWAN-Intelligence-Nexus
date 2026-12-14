"""Regras de conexões southbound, compartilhadas por JWT e API externa."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from typing import Any

from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.network_connection import (
    NetworkConnectionCreate,
    validate_provider_config,
)
from linx_shared.security.secrets import (
    encrypt_secret,
    generate_ingest_token,
    hash_ingest_token,
    load_secret_encryption_key,
)
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.providers.base import (
    ProviderError,
    ProviderUnsupportedOperation,
    connection_config,
)
from control_api.providers.factory import get_adapter

AdapterFactory = Callable[[NetworkConnection], Any]

logger = logging.getLogger(__name__)


class NetworkConnectionError(Exception):
    """Erro de conexão com semântica HTTP para as rotas consumidoras."""

    status_code = 400


class InvalidProviderConfigError(NetworkConnectionError):
    status_code = 422


class NetworkConnectionNotFoundError(NetworkConnectionError):
    status_code = 404


class DuplicateNetworkConnectionError(NetworkConnectionError):
    status_code = 409


def encrypt_config(config: dict[str, Any]) -> bytes | None:
    """Serializa e criptografa o config inteiro num blob único."""
    if not config:
        return None
    key = load_secret_encryption_key(settings.linx_encryption_key)
    envelope = encrypt_secret(json.dumps(config), key)
    return envelope.encode("utf-8")


def decrypt_config(connection: NetworkConnection) -> dict[str, Any]:
    """Descriptografa o config apenas em memória; corrupção vira ``{}``."""
    try:
        return connection_config(connection)
    except (ValueError, json.JSONDecodeError):
        return {}


def resolve_default_connection(
    db: Session, application: Application
) -> NetworkConnection:
    """Resolve a conexão default do app; apps legadas viram ChirpStack."""
    connection = db.scalar(
        select(NetworkConnection)
        .where(
            NetworkConnection.app_id == application.id,
            NetworkConnection.is_default.is_(True),
        )
        .order_by(NetworkConnection.created_at, NetworkConnection.id)
        .limit(1)
    )
    if connection is None:
        connection = db.scalar(
            select(NetworkConnection)
            .where(NetworkConnection.app_id == application.id)
            .order_by(NetworkConnection.created_at, NetworkConnection.id)
            .limit(1)
        )
    if connection is not None:
        return connection

    # Compatibilidade com apps anteriores ao backfill/migration.
    return NetworkConnection(
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="ChirpStack",
        provider_type="chirpstack",
        config_encrypted=None,
        ingest_token_hash=b"",
        is_default=True,
        status="active",
    )


def resolve_device_connection(
    db: Session, device: Device, application: Application
) -> NetworkConnection:
    """Conexão explícita do device ou a default do app."""
    if device.network_connection_id is not None:
        connection = db.get(NetworkConnection, device.network_connection_id)
        if connection is not None:
            return connection
    return resolve_default_connection(db, application)


class NetworkConnectionService:
    def __init__(
        self,
        adapter_factory: AdapterFactory | None = None,
    ) -> None:
        self._adapter_factory = adapter_factory or (
            lambda connection: get_adapter(connection)
        )

    def create(
        self,
        db: Session,
        *,
        tenant_id: uuid.UUID,
        app_id: uuid.UUID,
        payload: NetworkConnectionCreate,
    ) -> tuple[NetworkConnection, str]:
        try:
            config = validate_provider_config(
                payload.provider_type, payload.config
            )
        except ValueError as exc:
            raise InvalidProviderConfigError(str(exc)) from exc

        token = generate_ingest_token()
        connection = NetworkConnection(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            app_id=app_id,
            name=payload.name,
            provider_type=payload.provider_type,
            config_encrypted=encrypt_config(config),
            ingest_token_hash=hash_ingest_token(
                token, settings.linx_key_pepper
            ),
            is_default=payload.is_default,
            status="active",
        )

        adapter = self._adapter_factory(connection)
        try:
            adapter.validate_connection(connection)
            adapter.configure_ingest(connection, token)
        except ProviderUnsupportedOperation as exc:
            raise InvalidProviderConfigError(str(exc)) from exc
        except ProviderError as exc:
            raise InvalidProviderConfigError(str(exc)) from exc

        if payload.is_default:
            db.execute(
                update(NetworkConnection)
                .where(NetworkConnection.app_id == app_id)
                .values(is_default=False)
            )

        db.add(connection)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise DuplicateNetworkConnectionError(
                "A network connection with this name already exists for "
                "the application"
            ) from exc
        db.refresh(connection)
        return connection, token

    def list(self, db: Session, app_id: uuid.UUID) -> list[NetworkConnection]:
        return list(
            db.scalars(
                select(NetworkConnection)
                .where(NetworkConnection.app_id == app_id)
                .order_by(NetworkConnection.created_at, NetworkConnection.id)
            ).all()
        )

    def get(
        self, db: Session, app_id: uuid.UUID, connection_id: uuid.UUID
    ) -> NetworkConnection:
        connection = db.get(NetworkConnection, connection_id)
        if connection is None or connection.app_id != app_id:
            raise NetworkConnectionNotFoundError(
                "Network connection not found!"
            )
        return connection

    def delete(
        self, db: Session, app_id: uuid.UUID, connection_id: uuid.UUID
    ) -> None:
        connection = self.get(db, app_id, connection_id)
        adapter = self._adapter_factory(connection)
        try:
            adapter.deprovision_ingest(connection)
        except ProviderError as exc:
            logger.warning(
                "Failed to remove ingest callback for connection %s: %s",
                connection.id,
                exc,
            )
        db.delete(connection)
        db.commit()

    def rotate_ingest_token(
        self, db: Session, app_id: uuid.UUID, connection_id: uuid.UUID
    ) -> tuple[NetworkConnection, str]:
        connection = self.get(db, app_id, connection_id)
        token = generate_ingest_token()
        adapter = self._adapter_factory(connection)
        try:
            adapter.configure_ingest(connection, token)
        except ProviderUnsupportedOperation as exc:
            raise InvalidProviderConfigError(str(exc)) from exc
        except ProviderError as exc:
            raise InvalidProviderConfigError(str(exc)) from exc
        connection.ingest_token_hash = hash_ingest_token(
            token, settings.linx_key_pepper
        )
        db.commit()
        db.refresh(connection)
        return connection, token


def get_network_connection_service() -> NetworkConnectionService:
    return NetworkConnectionService()
