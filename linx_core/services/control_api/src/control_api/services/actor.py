"""Contexto de ator único para rotas JWT e externas (#375)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

ActorType = Literal["user", "api_key"]


@dataclass(frozen=True)
class ActorContext:
    """Identidade que executa a regra de negócio, sem saber a origem HTTP.

    ``actor_type`` distingue usuário (JWT) de chave de API; ``actor_id`` é o
    id do usuário ou da credencial. ``tenant_id`` é sempre derivado da
    aplicação. ``scopes`` é imutável para não vazar mutação entre camadas.
    """

    actor_type: ActorType
    actor_id: UUID
    tenant_id: UUID
    scopes: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.actor_type not in ("user", "api_key"):
            raise ValueError(f"invalid actor_type: {self.actor_type!r}")
        if not isinstance(self.scopes, frozenset):
            object.__setattr__(self, "scopes", frozenset(self.scopes))

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes
