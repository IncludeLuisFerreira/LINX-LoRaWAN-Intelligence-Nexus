"""Topologia declarativa de jobs, por tipo.

Este módulo é puro: não importa Pika nem abre conexão. Ele descreve filas,
DLQs e routing keys; `linx_shared.jobs.broker` aplica a declaração no canal.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from linx_shared.jobs.constants import (
    JOB_TYPE_PROVISION_APPLICATION,
    PROVISIONING_DEAD,
    PROVISIONING_DLQ,
    PROVISIONING_QUEUE,
    PROVISIONING_REQUESTED,
)
from linx_shared.messaging.events import (
    CANONICAL_EXCHANGE_TYPE,
    canonical_exchange,
    canonical_queue,
    canonical_routing_key,
)


@dataclass(frozen=True)
class JobTypeTopology:
    """Nomes de infraestrutura de um tipo de job."""

    job_type: str
    command_queue: str
    dead_letter_queue: str
    requested_routing_key: str
    dead_routing_key: str
    status_binding: str


def job_type_topology(
    job_type: str,
    command_queue: str | None = None,
) -> JobTypeTopology:
    """Deriva a topologia de um tipo.

    O tipo legado ``provisioning.application`` preserva os nomes já em uso.
    Tipos novos seguem ``linx.jobs.<tipo>`` / ``linx.jobs.<tipo>.dlq``.
    """
    cleaned = (job_type or "").strip()
    if not cleaned:
        raise ValueError("job_type não pode ser vazio")

    if cleaned == JOB_TYPE_PROVISION_APPLICATION:
        return JobTypeTopology(
            job_type=cleaned,
            command_queue=command_queue or PROVISIONING_QUEUE,
            dead_letter_queue=PROVISIONING_DLQ,
            requested_routing_key=PROVISIONING_REQUESTED,
            dead_routing_key=PROVISIONING_DEAD,
            status_binding=f"{cleaned}.#",
        )

    return JobTypeTopology(
        job_type=cleaned,
        command_queue=command_queue or f"linx.jobs.{cleaned}",
        dead_letter_queue=f"linx.jobs.{cleaned}.dlq",
        requested_routing_key=f"{cleaned}.requested",
        dead_routing_key=f"{cleaned}.dead",
        status_binding=f"{cleaned}.#",
    )


JOB_TYPE_TOPOLOGIES: tuple[JobTypeTopology, ...] = (
    job_type_topology(JOB_TYPE_PROVISION_APPLICATION),
)


@dataclass(frozen=True)
class CanonicalTopology:
    """Exchange, routing key e fila canônicos de uma aplicação (#376)."""

    app_id: str
    exchange: str
    exchange_type: str
    durable: bool
    routing_key: str
    queue: str
    binding_key: str


def canonical_topology(app_id: str) -> CanonicalTopology:
    """Deriva a topologia canônica do app sem tocar no broker."""
    cleaned = (app_id or "").strip()
    if not cleaned:
        raise ValueError("app_id não pode ser vazio")
    routing_key = canonical_routing_key(cleaned)
    return CanonicalTopology(
        app_id=cleaned,
        exchange=canonical_exchange(cleaned),
        exchange_type=CANONICAL_EXCHANGE_TYPE,
        durable=True,
        routing_key=routing_key,
        queue=canonical_queue(cleaned),
        binding_key=routing_key,
    )


def declare_canonical_topology(channel: Any, app_id: str) -> CanonicalTopology:
    """Aplica a topologia canônica idempotente no canal.

    Declara exchange, fila e binding.

    Assim como ``jobs.broker.declare_topology``, não importa Pika: o canal é
    usado por duck typing. Pode ser chamada a cada publicação.
    """
    topology = canonical_topology(app_id)
    channel.exchange_declare(
        exchange=topology.exchange,
        exchange_type=topology.exchange_type,
        durable=topology.durable,
    )
    channel.queue_declare(
        queue=topology.queue,
        durable=topology.durable,
    )
    channel.queue_bind(
        queue=topology.queue,
        exchange=topology.exchange,
        routing_key=topology.binding_key,
    )
    return topology


def topologies_for(job_types: Sequence[str]) -> tuple[JobTypeTopology, ...]:
    """Converte tipos em topologias, rejeitando lista vazia e duplicatas."""
    if not job_types:
        raise ValueError("informe ao menos um job_type")

    seen: set[str] = set()
    topologies: list[JobTypeTopology] = []
    for job_type in job_types:
        topology = job_type_topology(job_type)
        if topology.job_type in seen:
            raise ValueError(f"job_type duplicado: {topology.job_type}")
        seen.add(topology.job_type)
        topologies.append(topology)
    return tuple(topologies)
