"""Motor de regras de telemetria baseado em ``asteval`` (#94).

A cada telemetria **inserida** no TimescaleDB do tenant, as regras ativas da
aplicação são avaliadas. A expressão avaliada é sempre
``value <op> threshold``:

- o operador vem de uma whitelist fixa (:data:`ALLOWED_OPERATORS`);
- ``value`` e ``threshold`` entram como símbolos do interpretador, nunca
  interpolados no código da expressão;
- não há uso de ``eval``/``exec`` nativo em nenhum caminho.

Assim, um payload hostil não consegue injetar código: ele só pode fornecer o
valor numérico do campo monitorado.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from asteval import Interpreter

logger = logging.getLogger(__name__)

# Operadores aceitos. Qualquer outro valor na coluna ``operator`` faz a regra
# ser rejeitada (nunca vira código avaliado).
ALLOWED_OPERATORS: tuple[str, ...] = ("==", "!=", ">=", "<=", ">", "<")


class RuleError(ValueError):
    """Regra inválida ou expressão rejeitada pelo interpretador."""


def normalize_operator(operator: Any) -> str:
    """Valida o operador contra a whitelist e devolve a forma canônica."""
    text = str(operator or "").strip()
    if text not in ALLOWED_OPERATORS:
        raise RuleError(f"operador não permitido: {operator!r}")
    return text


def coerce_number(value: Any) -> float | None:
    """Converte ``value`` em ``float`` finito ou retorna ``None``.

    ``bool`` é rejeitado explicitamente (é subclasse de ``int`` em Python) e
    ``NaN``/``inf`` também, para que comparações nunca sejam feitas com
    valores degenerados.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except (ValueError, OverflowError):
            return None
    elif isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def extract_value(
    payload: Mapping[str, Any], sensor_field: str
) -> float | None:
    """Lê ``sensor_field`` (chave direta) do payload como número finito."""
    if not isinstance(payload, Mapping):
        return None
    if sensor_field not in payload:
        return None
    return coerce_number(payload[sensor_field])


@dataclass(frozen=True)
class Rule:
    """Regra ativa de uma aplicação, como persistida no banco do tenant."""

    id: str
    app_id: str
    sensor_field: str
    operator: str
    threshold: float
    action_type: str = "notification"


@dataclass(frozen=True)
class RuleViolation:
    """Resultado de uma regra violada por uma telemetria."""

    rule_id: str
    app_id: str
    dev_eui: str
    sensor_field: str
    operator: str
    threshold: float
    value: float
    action_type: str


@dataclass
class RulesEngineStats:
    """Contadores expostos em ``GET /health`` (sem Prometheus nesta issue)."""

    evaluated: int = 0
    violations: int = 0
    errors: int = 0
    rejected: int = 0

    def snapshot(self) -> dict[str, int]:
        return {
            "evaluated": self.evaluated,
            "violations": self.violations,
            "errors": self.errors,
            "rejected": self.rejected,
        }


def _discard(*_args: Any, **_kwargs: Any) -> None:
    """Writer silencioso: erros do ``asteval`` nunca vão para o stderr."""


def build_interpreter() -> Interpreter:
    """Cria um interpretador restrito (sem statements, sem imports)."""
    return Interpreter(
        minimal=True,
        no_import=True,
        writer=_discard,
        err_writer=_discard,
    )


class RulesEngine:
    """Avalia regras contra o payload de uma telemetria.

    O interpretador é reutilizado entre avaliações (criar um ``Interpreter``
    por evento seria caro); o acesso ao ``symtable`` é serializado por um
    ``threading.Lock`` e os símbolos do evento são sempre removidos no
    ``finally``, então nenhum valor de um tenant vaza para o próximo evento.
    """

    def __init__(self, interpreter: Interpreter | None = None) -> None:
        self._interpreter = interpreter or build_interpreter()
        self._lock = threading.Lock()
        self.stats = RulesEngineStats()

    def evaluate(self, rule: Rule, payload: Mapping[str, Any]) -> bool:
        """Retorna ``True`` quando a regra é violada pelo payload."""
        value = extract_value(payload, rule.sensor_field)
        if value is None:
            return False
        return self.evaluate_value(rule, value)

    def evaluate_value(self, rule: Rule, value: float) -> bool:
        """Avalia ``value <op> threshold`` para um valor numérico já lido."""
        operator = normalize_operator(rule.operator)
        threshold = coerce_number(rule.threshold)
        if threshold is None:
            raise RuleError(f"limiar inválido na regra {rule.id!r}")
        number = coerce_number(value)
        if number is None:
            raise RuleError(f"valor inválido na regra {rule.id!r}")

        expression = f"value {operator} threshold"
        with self._lock:
            symtable = self._interpreter.symtable
            symtable["value"] = number
            symtable["threshold"] = threshold
            try:
                result = self._interpreter(expression)
            finally:
                symtable.pop("value", None)
                symtable.pop("threshold", None)
            errors = getattr(self._interpreter, "error", None)
            if errors:
                del errors[:]
                raise RuleError(
                    f"expressão rejeitada na regra {rule.id!r}: "
                    f"{operator!r}"
                )

        if not isinstance(result, bool):
            raise RuleError(f"resultado não booleano na regra {rule.id!r}")
        return result

    def evaluate_all(
        self,
        rules: Iterable[Rule],
        *,
        app_id: str,
        dev_eui: str,
        payload: Mapping[str, Any],
    ) -> list[RuleViolation]:
        """Avalia todas as regras e devolve as violações encontradas.

        Regras de outra aplicação são descartadas (defesa em profundidade do
        isolamento entre tenants) e falhas de uma regra não impedem a
        avaliação das demais.
        """
        violations: list[RuleViolation] = []
        for rule in rules:
            if rule.app_id != app_id:
                self.stats.rejected += 1
                logger.warning(
                    "regra %s ignorada: app_id %r difere do envelope %r",
                    rule.id,
                    rule.app_id,
                    app_id,
                )
                continue

            self.stats.evaluated += 1
            try:
                violated = self.evaluate(rule, payload)
            except Exception as exc:  # noqa: BLE001
                self.stats.errors += 1
                logger.warning("falha ao avaliar a regra %s: %s", rule.id, exc)
                continue
            if not violated:
                continue

            value = extract_value(payload, rule.sensor_field)
            if value is None:  # pragma: no cover - defensivo
                continue
            violations.append(
                RuleViolation(
                    rule_id=rule.id,
                    app_id=app_id,
                    dev_eui=dev_eui,
                    sensor_field=rule.sensor_field,
                    operator=normalize_operator(rule.operator),
                    threshold=rule.threshold,
                    value=value,
                    action_type=rule.action_type,
                )
            )
            self.stats.violations += 1
            logger.warning(
                "regra violada: dev_eui=%s sensor=%s %s %s (regra %s)",
                dev_eui,
                rule.sensor_field,
                value,
                rule.operator,
                rule.id,
                extra={
                    "event": "rule_violated",
                    "rule_id": rule.id,
                    "app_id": app_id,
                    "dev_eui": dev_eui,
                    "sensor_field": rule.sensor_field,
                    "operator": rule.operator,
                    "threshold": rule.threshold,
                    "value": value,
                    "action_type": rule.action_type,
                },
            )
        return violations
