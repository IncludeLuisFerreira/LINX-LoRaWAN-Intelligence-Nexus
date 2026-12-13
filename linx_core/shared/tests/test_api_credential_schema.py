"""Testes do schema compartilhado de credencial de API (#375)."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from linx_shared.schemas.api_credential import (
    ApiCredentialCreate,
    ApiCredentialResponse,
    ApiCredentialWithKeyResponse,
)


def test_create_validates() -> None:
    created = ApiCredentialCreate(
        name="  Painel Cliente  ",
        scopes=["devices:read"],
        expires_at=None,
    )

    assert created.name == "Painel Cliente"
    with pytest.raises(ValidationError):
        ApiCredentialCreate(name="   ", scopes=["devices:read"])
    with pytest.raises(ValidationError):
        ApiCredentialCreate.model_validate(
            {"name": "x", "scopes": ["devices:read"], "extra": 1}
        )


def test_response_from_attributes() -> None:
    now = datetime.now(timezone.utc)
    credential_id = uuid4()
    source = SimpleNamespace(
        id=credential_id,
        name="Integração",
        key_prefix="linx_live_AbC12xYz",
        scopes=["apps:read"],
        expires_at=None,
        revoked_at=None,
        last_used_at=now,
        created_at=now,
    )

    response = ApiCredentialResponse.model_validate(source)

    assert response.id == credential_id
    assert response.key_prefix == "linx_live_AbC12xYz"
    assert response.last_used_at == now


def test_with_key_includes_key() -> None:
    now = datetime.now(timezone.utc)
    response = ApiCredentialWithKeyResponse(
        id=uuid4(),
        name="Integração",
        key_prefix="linx_live_AbC12xYz",
        scopes=["apps:read"],
        expires_at=None,
        revoked_at=None,
        last_used_at=None,
        created_at=now,
        key="linx_live_AbC12xYz-secret",
    )

    assert response.key == "linx_live_AbC12xYz-secret"
    assert "key" not in ApiCredentialResponse.model_fields
