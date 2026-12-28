"""Fakes de Docker usados pelos testes do provisioner.

A lógica de negócio recebe o client Docker por injeção de dependência. Estes
objetos reproduzem apenas o subconjunto da API do docker-py que o serviço
usa, mantendo os testes rápidos e independentes de um daemon real.
"""

from __future__ import annotations

import time
from typing import Any

HARDENED_HOST_CONFIG: dict[str, Any] = {
    "Privileged": False,
    "ReadonlyRootfs": True,
    "CapDrop": ["ALL"],
    "SecurityOpt": ["no-new-privileges:true"],
    "Memory": 256 * 1024 * 1024,
    "NanoCpus": 250_000_000,
    "PidsLimit": 128,
    "Tmpfs": {"/tmp": "size=16m,noexec,nosuid,nodev"},
    "NetworkMode": "linx-app-test",
}


def _labels_match(
    container: FakeContainer,
    pairs: list[tuple[str, str, str]],
) -> bool:
    """Avalia filtros de label aceitando `chave` ou `chave=valor`."""
    labels = container.attrs["Config"]["Labels"]
    for key, separator, expected in pairs:
        if separator:
            if labels.get(key) != expected:
                return False
        elif key not in labels:
            return False
    return True


class FakeContainer:
    """Container mínimo com os atributos consultados pelo provisioner."""

    def __init__(
        self,
        container_id: str,
        *,
        name: str | None = None,
        status: str = "running",
        labels: dict[str, str] | None = None,
        ports: dict[str, list[dict[str, str]]] | None = None,
        environment: dict[str, str] | None = None,
        host_config: dict[str, Any] | None = None,
        user: str = "1000:1000",
        networks: dict[str, Any] | None = None,
        internal: bool = True,
    ) -> None:
        self.id = container_id
        self.name = name or container_id
        self.status = status
        self.environment = environment or {}
        self.started = False
        self.removed = False
        self.forced = False
        self.remove_error: Exception | None = None
        self._network: FakeNetwork | None = None
        self.attrs: dict[str, Any] = {
            "Id": container_id,
            "Name": f"/{self.name}",
            "Config": {"Labels": labels or {}, "User": user},
            "NetworkSettings": {
                "Ports": ports or {},
                "Networks": networks or {},
            },
            "State": {"Running": status == "running"},
            "HostConfig": {
                **HARDENED_HOST_CONFIG,
                **(host_config or {}),
            },
        }

    def reload(self) -> None:
        self.attrs["State"]["Running"] = self.status == "running"

    def start(self) -> None:
        self.started = True
        self.status = "running"
        self.reload()

    def remove(self, *, force: bool = False) -> None:
        if self.remove_error is not None:
            raise self.remove_error
        self.removed = True
        self.forced = force
        self.status = "removed"
        if self._network is not None:
            (self._network.attrs.get("Containers") or {}).pop(self.id, None)
            self._network = None


class FakeNetwork:
    def __init__(
        self,
        name: str,
        *,
        labels: dict[str, str] | None = None,
        internal: bool = True,
    ) -> None:
        self.name = name
        self.id = f"network-{name}"
        self.removed = False
        self.remove_error: Exception | None = None
        self.attrs: dict[str, Any] = {
            "Name": name,
            "Labels": labels or {},
            "Containers": {},
            "Internal": internal,
        }

    def connect(self, container: "FakeContainer") -> None:
        self.attrs.setdefault("Containers", {})[container.id] = {
            "Name": container.name,
        }
        container._network = self
        container.attrs["NetworkSettings"].setdefault("Networks", {})[
            self.name
        ] = {}

    def remove(self) -> None:
        if self.remove_error is not None:
            raise self.remove_error
        if self.attrs.get("Containers"):
            import docker

            raise docker.errors.APIError(
                f"network {self.name} has active endpoints"
            )
        self.removed = True


class FakeContainers:
    """Coleção de containers que simula list/run do docker-py.

    Mantém a anexação container↔rede coerente: `run(..., network=...)` liga o
    container à `FakeNetwork` correspondente e `remove()` desliga. Assim um
    teste que remova a rede antes dos containers falha (a rede ainda tem
    endpoints), exercitando a ordem correta do deprovisionamento.
    """

    def __init__(self, networks: FakeNetworks | None = None) -> None:
        self.items: list[FakeContainer] = []
        self.run_calls: list[dict[str, Any]] = []
        self.list_error: Exception | None = None
        self.run_errors: list[Exception] = []
        self.run_delay = 0.0
        self._networks = networks

    def list(
        self,
        all: bool = False,
        filters: dict[str, Any] | None = None,
    ) -> list[FakeContainer]:
        if self.list_error is not None:
            raise self.list_error
        # Containers removidos não aparecem mais na listagem.
        items = [
            container for container in self.items if not container.removed
        ]
        if not filters:
            return items

        label = filters.get("label")
        if not label:
            return items

        # O docker-py aceita `label` como string única ou lista (AND lógico).
        labels = [label] if isinstance(label, str) else list(label)
        pairs = [entry.partition("=") for entry in labels if entry]
        if not pairs:
            return items
        return [
            container for container in items if _labels_match(container, pairs)
        ]

    def run(self, image: str, **kwargs: Any) -> FakeContainer:
        self.run_calls.append({"image": image, **kwargs})
        if self.run_delay:
            time.sleep(self.run_delay)
        if self.run_errors:
            raise self.run_errors.pop(0)

        name = kwargs.get("name")
        if name and any(
            container.name == name and not container.removed
            for container in self.items
        ):
            import docker

            raise docker.errors.APIError(
                "Conflict. The container name "
                f'"/{name}" is already in use by another container.'
            )

        labels = dict(kwargs.get("labels") or {})
        ports = dict(kwargs.get("ports") or {})
        published = {
            container_port: [
                {"HostIp": host_ip, "HostPort": str(host_port)}
                for host_ip, host_port in [mapping]
            ]
            for container_port, mapping in ports.items()
        }
        container = FakeContainer(
            f"container-{len(self.items) + 1}",
            name=name,
            labels=labels,
            ports=published,
            environment=dict(kwargs.get("environment") or {}),
            host_config={
                "Privileged": bool(kwargs.get("privileged", False)),
                "ReadonlyRootfs": bool(kwargs.get("read_only", False)),
                "CapDrop": list(kwargs.get("cap_drop") or []),
                "SecurityOpt": list(kwargs.get("security_opt") or []),
                "Memory": 1 if kwargs.get("mem_limit") else 0,
                "NanoCpus": int(kwargs.get("nano_cpus") or 0),
                "PidsLimit": kwargs.get("pids_limit"),
                "Tmpfs": dict(kwargs.get("tmpfs") or {}),
                "NetworkMode": kwargs.get("network") or "default",
            },
            user=str(kwargs.get("user") or ""),
        )
        self.items.append(container)

        network_name = kwargs.get("network")
        if network_name and self._networks is not None:
            network = self._networks.items.get(network_name)
            if network is not None:
                network.connect(container)
        return container


class FakeNetworks:
    """Rede fake com get/create idempotente."""

    def __init__(self) -> None:
        self.items: dict[str, FakeNetwork] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.get_error: Exception | None = None
        self.create_error: Exception | None = None

    def get(self, name: str) -> FakeNetwork:
        if self.get_error is not None:
            raise self.get_error
        try:
            return self.items[name]
        except KeyError:
            import docker

            raise docker.errors.NotFound(f"network {name} not found")

    def create(self, name: str, **kwargs: Any) -> FakeNetwork:
        self.create_calls.append({"name": name, **kwargs})
        if self.create_error is not None:
            raise self.create_error
        network = FakeNetwork(
            name,
            labels=kwargs.get("labels"),
            internal=bool(kwargs.get("internal", False)),
        )
        self.items[name] = network
        return network


class FakeDockerClient:
    """Client Docker mínimo com containers e networks isolados por teste."""

    def __init__(self) -> None:
        self.networks = FakeNetworks()
        self.containers = FakeContainers(self.networks)
        self.closed = False

    def close(self) -> None:
        self.closed = True
