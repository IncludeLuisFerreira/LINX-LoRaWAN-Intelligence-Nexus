"""Testes do ActorContext (#375)."""

import dataclasses

import pytest

from control_api.services.actor import ActorContext

TENANT = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
ACTOR = "8a2b4c6d-1e3f-4a5b-8c7d-9e0f1a2b3c4d"


def _uuid(value: str):
    import uuid

    return uuid.UUID(value)


def test_actor_user():
    actor = ActorContext(
        actor_type="user",
        actor_id=_uuid(ACTOR),
        tenant_id=_uuid(TENANT),
        scopes={"devices:read"},
    )

    assert actor.actor_type == "user"
    assert actor.actor_id == _uuid(ACTOR)
    assert actor.tenant_id == _uuid(TENANT)
    assert actor.has_scope("devices:read")
    assert not actor.has_scope("devices:write")


def test_actor_api_key():
    actor = ActorContext(
        actor_type="api_key",
        actor_id=_uuid(ACTOR),
        tenant_id=_uuid(TENANT),
        scopes=frozenset({"apps:read"}),
    )

    assert actor.actor_type == "api_key"
    assert actor.scopes == frozenset({"apps:read"})


def test_scopes_frozen():
    actor = ActorContext(
        actor_type="user",
        actor_id=_uuid(ACTOR),
        tenant_id=_uuid(TENANT),
        scopes={"apps:read"},
    )

    assert isinstance(actor.scopes, frozenset)
    with pytest.raises(dataclasses.FrozenInstanceError):
        actor.tenant_id = _uuid(TENANT)  # type: ignore[misc]
    with pytest.raises(AttributeError):
        actor.scopes.add("devices:write")  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        ActorContext(
            actor_type="robot",  # type: ignore[arg-type]
            actor_id=_uuid(ACTOR),
            tenant_id=_uuid(TENANT),
        )
