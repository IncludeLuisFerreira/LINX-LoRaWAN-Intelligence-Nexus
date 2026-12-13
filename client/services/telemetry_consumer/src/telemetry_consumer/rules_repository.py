"""Repositório das regras do tenant, com cache em memória (#94).

As regras vivem na tabela ``rules`` do TimescaleDB do tenant
(``client/db/schema.sql``). Cada pod atende uma aplicação, mas a consulta
filtra por ``app_id`` de qualquer forma: é a mesma defesa em profundidade da
leitura de telemetria.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from telemetry_consumer.rules_engine import (
    Rule,
    RuleError,
    coerce_number,
    normalize_operator,
)

logger = logging.getLogger(__name__)

RULES_QUERY = """
    SELECT id::text AS id,
           app_id,
           sensor_field,
           operator,
           threshold,
           action_type
    FROM rules
    WHERE app_id = $1
    ORDER BY created_at, id
"""


def row_to_rule(row: Mapping[str, Any]) -> Rule | None:
    """Converte uma linha do banco em :class:`Rule` ou ``None`` se inválida.

    Regras malformadas (operador fora da whitelist, limiar não numérico) são
    registradas em log e ignoradas; nunca derrubam a ingestão.
    """
    try:
        threshold = coerce_number(row["threshold"])
        if threshold is None:
            raise RuleError("limiar não numérico")
        return Rule(
            id=str(row["id"]),
            app_id=str(row["app_id"]),
            sensor_field=str(row["sensor_field"]),
            operator=normalize_operator(row["operator"]),
            threshold=threshold,
            action_type=str(row["action_type"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("regra inválida ignorada: %s", exc)
        return None


async def load_rules(pool: Any, app_id: str) -> list[Rule]:
    """Busca as regras de uma aplicação no banco do tenant."""
    async with pool.acquire() as connection:
        rows = await connection.fetch(RULES_QUERY, app_id)
    rules: list[Rule] = []
    for row in rows:
        rule = row_to_rule(row)
        if rule is not None:
            rules.append(rule)
    return rules


class RulesRepository:
    """Cache TTL das regras, com backoff em caso de falha de banco.

    A avaliação acontece no caminho da ingestão, então a leitura das regras
    não pode custar uma ida ao banco por evento. Em caso de falha, as regras
    em cache continuam valendo e a próxima tentativa é adiada por
    ``failure_backoff_seconds``.

    O backoff vale também quando ainda não há cache: a aplicação tentada é
    rastreada separadamente das regras em cache, então uma tabela ausente ou
    banco fora do ar na primeira leitura não provoca uma consulta por evento.
    """

    def __init__(
        self,
        *,
        refresh_seconds: float = 30.0,
        failure_backoff_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._refresh_seconds = max(0.0, refresh_seconds)
        self._failure_backoff_seconds = max(0.0, failure_backoff_seconds)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._rules: tuple[Rule, ...] = ()
        self._app_id: str | None = None
        self._attempted_app_id: str | None = None
        self._next_refresh_at = 0.0

    @property
    def cached(self) -> tuple[Rule, ...]:
        """Regras atualmente em cache (última leitura bem-sucedida)."""
        return self._rules

    def invalidate(self) -> None:
        """Força uma nova leitura na próxima avaliação."""
        self._next_refresh_at = 0.0

    async def rules_for(self, pool: Any, app_id: str) -> list[Rule]:
        """Devolve as regras da aplicação, respeitando o TTL do cache."""
        now = self._clock()
        if self._backoff_active(app_id, now):
            return self._cached_for(app_id)

        async with self._lock:
            now = self._clock()
            if self._backoff_active(app_id, now):
                return self._cached_for(app_id)
            try:
                rules = await load_rules(pool, app_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "falha ao carregar regras do tenant %s: %s",
                    app_id,
                    exc,
                )
                self._attempted_app_id = app_id
                self._next_refresh_at = now + self._failure_backoff_seconds
                return self._cached_for(app_id)
            self._rules = tuple(rules)
            self._app_id = app_id
            self._attempted_app_id = app_id
            self._next_refresh_at = now + self._refresh_seconds
            logger.debug(
                "%d regra(s) carregada(s) para o tenant %s",
                len(self._rules),
                app_id,
            )
            return list(self._rules)

    def _backoff_active(self, app_id: str, now: float) -> bool:
        """Indica se a tentativa para ``app_id`` ainda está adiada."""
        return self._attempted_app_id == app_id and now < self._next_refresh_at

    def _cached_for(self, app_id: str) -> list[Rule]:
        """Regras em cache para ``app_id`` (vazio se o cache é de outro)."""
        if self._app_id == app_id:
            return list(self._rules)
        return []
