from __future__ import annotations

import logging
import random
import secrets
import socket
import threading
from dataclasses import dataclass
from typing import Any

import docker
import grpc
from linx_shared.app_service_token import derive_app_service_token

logger = logging.getLogger(__name__)

MANAGED_LABEL = "linx.managed-by"
APP_LABEL = "linx.application.id"
MANAGED_BY = "linx-core"

PORT_COLLISION_FRAGMENTS = (
    "port is already allocated",
    "address already in use",
)
NAME_CONFLICT_FRAGMENTS = (
    "conflict",
    "already in use",
)
MAX_PORT_ATTEMPTS = 5
DEFAULT_MEM_LIMIT = "256m"
DEFAULT_CPU_LIMIT = 0.25
DEFAULT_PIDS_LIMIT = 128
DEFAULT_READ_ONLY_ROOTFS = True
DEFAULT_TMPFS_SIZE = "16m"
DEFAULT_USER = "1000:1000"
TMPFS_HARDENING_OPTIONS = ("noexec", "nosuid", "nodev")

# Locks por aplicação: duas chamadas concorrentes para o mesmo app não podem
# passar juntas pelo check-then-act e tentar criar dois containers com o mesmo
# nome. O servidor gRPC atende em múltiplas threads, então a serialização é
# necessária mesmo com uma única instância do processo.
_APP_LOCKS: dict[str, threading.Lock] = {}
_APP_LOCKS_GUARD = threading.Lock()


class ProvisioningError(RuntimeError):
    """Erro de provisionamento já traduzido para um status gRPC."""

    def __init__(
        self,
        message: str,
        *,
        status: grpc.StatusCode = grpc.StatusCode.INTERNAL,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class PortPoolExhausted(ProvisioningError):
    """Nenhuma porta livre no pool configurado (esgotamento de capacidade)."""

    def __init__(self, port_min: int, port_max: int) -> None:
        super().__init__(
            f"Nenhuma porta livre no range {port_min}-{port_max}",
            status=grpc.StatusCode.RESOURCE_EXHAUSTED,
        )


@dataclass(frozen=True)
class ProvisionResult:
    """Dados públicos devolvidos ao identity_api."""

    container_id: str
    port: int
    network: str
    image: str
    status: str
    created: bool
    mqtt_topic: str


@dataclass(frozen=True)
class DeprovisionResult:
    """Resultado da remoção dos recursos Docker de uma aplicação."""

    network: str
    removed: bool
    containers_removed: int


def _network_name(prefix: str, app_id: str) -> str:
    return f"{prefix}-{app_id}"


def mqtt_topic_for(app_id: str) -> str:
    """Tópico MQTT de uplink consumido pelo tenant."""
    return f"application/{app_id}/device/+/event/up"


def _published_host_ports(client: docker.DockerClient) -> set[int]:
    """Coleta portas do host publicadas por qualquer container gerenciado.

    Considera containers parados também: eles mantêm a alocação de porta no
    Docker até serem removidos e podem voltar a rodar.
    """
    try:
        containers = client.containers.list(all=True)
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Docker daemon indisponível: {exc}",
            status=grpc.StatusCode.UNAVAILABLE,
        ) from exc

    used: set[int] = set()
    for container in containers:
        ports = container.attrs.get("NetworkSettings", {}).get("Ports") or {}
        for mappings in ports.values():
            for mapping in mappings or []:
                host_port = mapping.get("HostPort")
                if host_port:
                    used.add(int(host_port))
    return used


def _is_port_free(port: int, bind_host: str) -> bool:
    """Testa bind local antes de pedir a publicação ao Docker.

    No modo host, detecta processos que não aparecem na API do Docker. Dentro
    do container do provisioner, o bind ocorre no namespace do próprio
    container; nesse caso a garantia final é o retry quando o Docker rejeita
    a porta já alocada.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((bind_host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def allocate_port(
    client: docker.DockerClient,
    port_min: int,
    port_max: int,
    bind_host: str,
    *,
    rng: random.Random | None = None,
    exclude_ports: set[int] | None = None,
) -> int:
    """Sorteia uma porta livre no range configurado.

    Usa `secrets.SystemRandom` em produção (CSPRNG) e permite injetar um
    `random.Random` semeado nos testes. Portas já publicadas no Docker, já
    tentadas nesta chamada e indisponíveis no bind do host são descartadas.
    """
    if port_min > port_max:
        raise ValueError("port_min não pode ser maior que port_max")

    used = _published_host_ports(client)
    excluded = exclude_ports or set()
    candidates = list(range(port_min, port_max + 1))
    (rng or secrets.SystemRandom()).shuffle(candidates)

    for port in candidates:
        if port in used or port in excluded:
            continue
        if _is_port_free(port, bind_host):
            return port

    raise PortPoolExhausted(port_min, port_max)


def ensure_network(
    client: docker.DockerClient,
    app_id: str,
    prefix: str,
    *,
    internal: bool = True,
) -> Any:
    """Cria ou reutiliza a rede bridge dedicada da aplicação.

    Por padrão a rede é ``internal`` (sem rota externa): o egress fica negado
    no namespace Docker. Quando o operador precisa de egress, ele conecta o
    container a uma rede administrativa allowlisted por firewall do host.
    """
    name = _network_name(prefix, app_id)
    labels = {
        MANAGED_LABEL: MANAGED_BY,
        APP_LABEL: app_id,
    }

    try:
        network = client.networks.get(name)
    except docker.errors.NotFound:
        network = None
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Falha ao consultar rede {name}: {exc}",
            status=grpc.StatusCode.UNAVAILABLE,
        ) from exc

    if network is not None:
        attrs = getattr(network, "attrs", {}) or {}
        if bool(attrs.get("Internal")) != bool(internal):
            raise ProvisioningError(
                f"Rede {name} existente tem política de isolamento "
                f"incompatível (Internal={attrs.get('Internal')}); "
                "recrie a rede via deprovisionamento explícito.",
                status=grpc.StatusCode.FAILED_PRECONDITION,
            )
        return network

    try:
        return client.networks.create(
            name,
            driver="bridge",
            internal=internal,
            labels=labels,
        )
    except docker.errors.APIError as exc:
        raise ProvisioningError(
            f"Falha ao criar rede {name}: {exc}",
            status=grpc.StatusCode.INTERNAL,
        ) from exc


def _remove_application_containers(
    client: docker.DockerClient,
    app_id: str,
) -> int:
    """Remove os containers gerenciados da aplicação e devolve a contagem."""
    removed = 0
    for container in _find_containers(client, app_id):
        try:
            container.remove(force=True)
        except docker.errors.NotFound:
            continue
        except docker.errors.DockerException as exc:
            raise ProvisioningError(
                f"Falha ao remover container da aplicação {app_id}: {exc}",
                status=grpc.StatusCode.INTERNAL,
            ) from exc
        removed += 1
    return removed


def _remove_application_network(
    client: docker.DockerClient,
    app_id: str,
    network_prefix: str,
) -> bool:
    """Remove a rede dedicada, recusando redes de outra aplicação.

    A checagem de labels evita apagar uma rede compartilhada por engano. Redes
    legadas sem labels só são removidas quando não têm nenhum endpoint ativo.
    """
    name = _network_name(network_prefix, app_id)

    try:
        network = client.networks.get(name)
    except docker.errors.NotFound:
        return False
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Falha ao consultar rede {name}: {exc}",
            status=grpc.StatusCode.UNAVAILABLE,
        ) from exc

    attrs = getattr(network, "attrs", {}) or {}
    labels = attrs.get("Labels") or {}
    managed_by = labels.get(MANAGED_LABEL)
    labeled_app = labels.get(APP_LABEL)
    if managed_by not in (None, MANAGED_BY) or labeled_app not in (
        None,
        app_id,
    ):
        raise ProvisioningError(
            f"Rede {name} não pertence à aplicação {app_id}",
            status=grpc.StatusCode.FAILED_PRECONDITION,
        )

    if attrs.get("Containers"):
        raise ProvisioningError(
            f"Rede {name} ainda possui containers conectados",
            status=grpc.StatusCode.FAILED_PRECONDITION,
        )

    try:
        network.remove()
    except docker.errors.NotFound:
        return False
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Falha ao remover rede {name}: {exc}",
            status=grpc.StatusCode.INTERNAL,
        ) from exc
    return True


def deprovision_application(
    client: docker.DockerClient,
    app_id: str,
    *,
    network_prefix: str,
) -> DeprovisionResult:
    """Remove container e rede dedicada da aplicação de forma idempotente.

    O container é removido antes da rede porque o Docker não permite apagar uma
    rede com endpoints ativos. Se restar qualquer container conectado à rede
    (por exemplo, de outra aplicação), a rede é preservada e o erro é exposto.
    """
    with _app_lock(app_id):
        network = _network_name(network_prefix, app_id)
        containers_removed = _remove_application_containers(client, app_id)
        network_removed = _remove_application_network(
            client,
            app_id,
            network_prefix,
        )

    return DeprovisionResult(
        network=network,
        removed=containers_removed > 0 or network_removed,
        containers_removed=containers_removed,
    )


def _find_containers(client: docker.DockerClient, app_id: str) -> list[Any]:
    # Guarda de ownership simétrica à das redes: só containers rotulados como
    # nossos E da aplicação são alvo de reuse/remoção. Container criado à mão
    # apenas com `linx.application.id` (sem `linx.managed-by=linx-core`) não
    # é sequestrado nem force-removido. O Docker trata múltiplos filtros de
    # label como AND.
    try:
        return client.containers.list(
            all=True,
            filters={
                "label": [
                    f"{MANAGED_LABEL}={MANAGED_BY}",
                    f"{APP_LABEL}={app_id}",
                ]
            },
        )
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Docker daemon indisponível: {exc}",
            status=grpc.StatusCode.UNAVAILABLE,
        ) from exc


def _find_app_containers(
    client: docker.DockerClient,
    app_id: str,
) -> list[Any]:
    """Lista todos os containers da aplicação, gerenciados ou não.

    Diferente de `_find_containers`, não aplica a label `linx.managed-by`: aqui
    queremos detectar containers criados à mão para o mesmo app (que podem
    colidir com o nome do nosso container) antes de tentar criar um segundo.
    """
    try:
        return client.containers.list(
            all=True,
            filters={"label": f"{APP_LABEL}={app_id}"},
        )
    except docker.errors.DockerException as exc:
        raise ProvisioningError(
            f"Docker daemon indisponível: {exc}",
            status=grpc.StatusCode.UNAVAILABLE,
        ) from exc


def _container_labels(container: Any) -> dict[str, str]:
    attrs = getattr(container, "attrs", {}) or {}
    return (attrs.get("Config") or {}).get("Labels") or {}


def _container_name(container: Any) -> str:
    name = getattr(container, "name", None)
    if name:
        return str(name)
    attrs = getattr(container, "attrs", {}) or {}
    return str(attrs.get("Name") or container.id)


def _reject_unmanaged_containers(
    client: docker.DockerClient, app_id: str
) -> None:
    """Falha explícita se houver container não gerenciado para o mesmo app.

    Criar um segundo container colidiria no nome ou deixaria dois processos
    disputando a mesma aplicação. O operador precisa remover/rotular o
    container existente antes de o provisioner assumir.
    """
    unmanaged = [
        container
        for container in _find_app_containers(client, app_id)
        if _container_labels(container).get(MANAGED_LABEL) != MANAGED_BY
    ]
    if not unmanaged:
        return

    details = ", ".join(
        f"{container.id} ({_container_name(container)})"
        for container in unmanaged
    )
    raise ProvisioningError(
        f"Container(s) não gerenciado(s) para a aplicação {app_id}: "
        f"{details}. Remova o container ou adicione a label "
        f"{MANAGED_LABEL}={MANAGED_BY} antes de provisionar.",
        status=grpc.StatusCode.FAILED_PRECONDITION,
    )


def _host_config(container: Any) -> dict[str, Any]:
    attrs = getattr(container, "attrs", {}) or {}
    return attrs.get("HostConfig") or {}


def _security_opt_has_no_new_privileges(container: Any) -> bool:
    options = _host_config(container).get("SecurityOpt") or []
    return any(
        str(option).lower().startswith("no-new-privileges")
        for option in options
    )


def _cap_drop_all(container: Any) -> bool:
    caps = _host_config(container).get("CapDrop") or []
    return any(str(cap).upper() == "ALL" for cap in caps)


def _is_root_user(user: str | None) -> bool:
    cleaned = (user or "").strip().lower()
    if not cleaned:
        return True
    uid = cleaned.split(":", 1)[0].strip()
    return uid in {"", "0", "root"}


def _tmpfs_is_hardened(container: Any) -> bool:
    tmpfs = _host_config(container).get("Tmpfs") or {}
    if not isinstance(tmpfs, dict):
        return False
    options = str(tmpfs.get("/tmp") or "")
    tokens = {token.strip().lower() for token in options.split(",")}
    return all(option in tokens for option in TMPFS_HARDENING_OPTIONS)


def _container_networks(container: Any) -> set[str]:
    networks = container.attrs.get("NetworkSettings", {}).get("Networks") or {}
    return {str(name) for name in networks}


def _container_network_mode(container: Any) -> str:
    return str(_host_config(container).get("NetworkMode") or "").strip()


def is_hardened_container(
    container: Any,
    *,
    expected_network: str | None = None,
    egress_network: str = "",
) -> bool:
    """Confere se o container existente foi criado com o perfil seguro.

    Containers legados (criados antes da issue #440) não têm limites, user
    não-root, read_only, cap_drop, tmpfs endurecido, no-new-privileges ou
    isolamento de rede. Eles não são recriados silenciosamente: o provisioner
    recusa reutilizá-los e o operador precisa executar deprovision explícito e
    provisionar novamente.
    """
    host = _host_config(container)
    memory = host.get("Memory") or 0
    nano_cpus = host.get("NanoCpus") or 0
    pids_limit = host.get("PidsLimit")
    user = (container.attrs.get("Config") or {}).get("User")
    attached = _container_networks(container)
    allowed_networks = {expected_network} if expected_network else set()
    if egress_network:
        allowed_networks.add(egress_network)
    network_mode = _container_network_mode(container)
    network_ok = bool(attached) and attached.issubset(allowed_networks)
    if allowed_networks:
        network_ok = network_ok and network_mode == expected_network
    network_ok = network_ok and network_mode not in {
        "host",
        "none",
        "bridge",
        "default",
        "",
    }
    return all(
        (
            not bool(host.get("Privileged")),
            bool(host.get("ReadonlyRootfs")),
            _cap_drop_all(container),
            _security_opt_has_no_new_privileges(container),
            isinstance(memory, (int, float)) and memory > 0,
            isinstance(nano_cpus, (int, float)) and nano_cpus > 0,
            isinstance(pids_limit, (int, float)) and pids_limit > 0,
            not _is_root_user(user),
            _tmpfs_is_hardened(container),
            network_ok,
        )
    )


def _reject_legacy_managed_container(
    client: docker.DockerClient,
    container: Any,
    app_id: str,
    *,
    expected_network: str,
    egress_network: str = "",
) -> None:
    network_internal = False
    try:
        network = client.networks.get(expected_network)
        attrs = getattr(network, "attrs", {}) or {}
        network_internal = bool(attrs.get("Internal"))
    except docker.errors.DockerException:
        network_internal = False
    hardened = is_hardened_container(
        container,
        expected_network=expected_network,
        egress_network=egress_network,
    )
    if hardened and network_internal:
        return
    logger.warning(
        "Container legado para aplicação %s (%s) sem perfil de isolamento "
        "completo; recusando reutilização.",
        app_id,
        getattr(container, "id", "desconhecido"),
    )
    raise ProvisioningError(
        f"Container existente da aplicação {app_id} "
        f"({getattr(container, 'id', 'desconhecido')}) não atende os limites "
        "de segurança (CPU/RAM/PIDs/read_only/cap_drop/no-new-privileges/"
        "user não-root/tmpfs/rede interna). Execute DeprovisionApplication "
        "e depois ProvisionApplication para recriá-lo explicitamente.",
        status=grpc.StatusCode.FAILED_PRECONDITION,
    )


def _published_port(container: Any, container_port: int) -> int:
    ports = container.attrs.get("NetworkSettings", {}).get("Ports") or {}
    mappings = ports.get(f"{container_port}/tcp") or []
    if not mappings:
        raise ProvisioningError(
            "Container existente não possui porta publicada",
            status=grpc.StatusCode.INTERNAL,
        )
    return int(mappings[0]["HostPort"])


def _result_from_existing(
    container: Any,
    *,
    container_port: int,
    network: str,
    image: str,
    app_id: str,
) -> ProvisionResult:
    if container.status != "running":
        try:
            container.start()
        except docker.errors.DockerException as exc:
            raise ProvisioningError(
                f"Falha ao iniciar container existente: {exc}",
                status=grpc.StatusCode.INTERNAL,
            ) from exc
        container.reload()

    # Reflete o container real: configuração pode ter mudado desde a criação.
    actual_image = container.attrs.get("Config", {}).get("Image") or image
    networks = container.attrs.get("NetworkSettings", {}).get("Networks") or {}
    actual_network = next(iter(networks), network)

    return ProvisionResult(
        container_id=container.id,
        port=_published_port(container, container_port),
        network=actual_network,
        image=actual_image,
        status=container.status,
        created=False,
        mqtt_topic=mqtt_topic_for(app_id),
    )


def _is_port_collision(exc: docker.errors.APIError) -> bool:
    message = str(exc).lower()
    return any(fragment in message for fragment in PORT_COLLISION_FRAGMENTS)


def _is_name_conflict(exc: docker.errors.APIError) -> bool:
    message = str(exc).lower()
    return any(fragment in message for fragment in NAME_CONFLICT_FRAGMENTS)


def _app_lock(app_id: str) -> threading.Lock:
    """Retorna o lock exclusivo da aplicação, criando-o sob demanda."""
    with _APP_LOCKS_GUARD:
        return _APP_LOCKS.setdefault(app_id, threading.Lock())


def provision_application(
    client: docker.DockerClient,
    app_id: str,
    *,
    image: str,
    port_min: int,
    port_max: int,
    bind_host: str,
    network_prefix: str,
    container_port: int,
    app_service_token_pepper: str,
    mem_limit: str = DEFAULT_MEM_LIMIT,
    cpu_limit: float = DEFAULT_CPU_LIMIT,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    read_only_rootfs: bool = DEFAULT_READ_ONLY_ROOTFS,
    tmpfs_size: str = DEFAULT_TMPFS_SIZE,
    user: str = DEFAULT_USER,
    network_internal: bool = True,
    egress_network: str = "",
    tenant_plan: str = "",
) -> ProvisionResult:
    """Provisiona (ou reaproveita) o container Docker de uma aplicação.

    A operação é serializada por `app_id` e idempotente por label: se já
    existir container, ele é iniciado (se necessário) e os mesmos dados são
    retornados. O `DB_PASSWORD` é gerado aqui e nunca entra no resultado
    público. O `APP_SERVICE_TOKEN` é derivado do `app_id` com o pepper, de
    modo que cada aplicação recebe uma credencial distinta.
    """
    with _app_lock(app_id):
        return _provision_application_locked(
            client,
            app_id,
            image=image,
            port_min=port_min,
            port_max=port_max,
            bind_host=bind_host,
            network_prefix=network_prefix,
            container_port=container_port,
            app_service_token_pepper=app_service_token_pepper,
            mem_limit=mem_limit,
            cpu_limit=cpu_limit,
            pids_limit=pids_limit,
            read_only_rootfs=read_only_rootfs,
            tmpfs_size=tmpfs_size,
            user=user,
            network_internal=network_internal,
            egress_network=egress_network,
            tenant_plan=tenant_plan,
        )


def _provision_application_locked(
    client: docker.DockerClient,
    app_id: str,
    *,
    image: str,
    port_min: int,
    port_max: int,
    bind_host: str,
    network_prefix: str,
    container_port: int,
    app_service_token_pepper: str,
    mem_limit: str = DEFAULT_MEM_LIMIT,
    cpu_limit: float = DEFAULT_CPU_LIMIT,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    read_only_rootfs: bool = DEFAULT_READ_ONLY_ROOTFS,
    tmpfs_size: str = DEFAULT_TMPFS_SIZE,
    user: str = DEFAULT_USER,
    network_internal: bool = True,
    egress_network: str = "",
    tenant_plan: str = "",
) -> ProvisionResult:
    existing = _find_containers(client, app_id)
    if len(existing) > 1:
        raise ProvisioningError(
            f"Múltiplos containers encontrados para {app_id}",
            status=grpc.StatusCode.ABORTED,
        )
    expected_network = _network_name(network_prefix, app_id)
    if existing:
        _reject_legacy_managed_container(
            client,
            existing[0],
            app_id,
            expected_network=expected_network,
            egress_network=egress_network,
        )
        return _result_from_existing(
            existing[0],
            container_port=container_port,
            network=expected_network,
            image=image,
            app_id=app_id,
        )

    # Não há container gerenciado, mas pode existir um container criado à mão
    # para o mesmo app: criar outro colidiria no nome ou duplicaria o processo.
    _reject_unmanaged_containers(client, app_id)

    network = ensure_network(
        client,
        app_id,
        network_prefix,
        internal=network_internal,
    )
    environment = {
        "APP_ID": app_id,
        "APP_SERVICE_TOKEN": derive_app_service_token(
            app_id, app_service_token_pepper
        ),
        "DB_PASSWORD": secrets.token_urlsafe(16),
        "MQTT_TOPIC": mqtt_topic_for(app_id),
        # Seed do plano de retenção; o edge também sincroniza mudanças depois.
        "TENANT_PLAN": (tenant_plan or "").strip(),
    }
    labels = {
        MANAGED_LABEL: MANAGED_BY,
        APP_LABEL: app_id,
    }

    tried_ports: set[int] = set()
    for _ in range(MAX_PORT_ATTEMPTS):
        port = allocate_port(
            client,
            port_min,
            port_max,
            bind_host,
            exclude_ports=tried_ports,
        )
        tried_ports.add(port)

        try:
            container = client.containers.run(
                image,
                detach=True,
                name=f"{network_prefix}-{app_id}",
                ports={f"{container_port}/tcp": (bind_host, port)},
                environment=environment,
                network=network.name,
                labels=labels,
                restart_policy={"Name": "unless-stopped"},
                privileged=False,
                user=user,
                security_opt=["no-new-privileges:true"],
                cap_drop=["ALL"],
                read_only=read_only_rootfs,
                mem_limit=mem_limit,
                nano_cpus=int(cpu_limit * 1_000_000_000),
                pids_limit=pids_limit,
                tmpfs={"/tmp": (f"size={tmpfs_size},noexec,nosuid,nodev")},
            )
        except docker.errors.ImageNotFound as exc:
            raise ProvisioningError(
                f"Imagem {image} não encontrada: {exc}",
                status=grpc.StatusCode.FAILED_PRECONDITION,
            ) from exc
        except docker.errors.APIError as exc:
            # Outro processo pode ter ocupado a porta entre o bind check e o
            # run; nesse caso vale tentar a próxima porta.
            if _is_port_collision(exc):
                continue
            # O nome do container é derivado do app; se já existir um
            # container com esse nome que não é o nosso, é falha de
            # pré-condição, não bug.
            if _is_name_conflict(exc):
                raise ProvisioningError(
                    "Já existe um container com o nome "
                    f"{network_prefix}-{app_id}: {exc}. Remova o container "
                    "conflitante antes de provisionar.",
                    status=grpc.StatusCode.FAILED_PRECONDITION,
                ) from exc
            raise ProvisioningError(
                f"Falha ao criar container: {exc}",
                status=grpc.StatusCode.INTERNAL,
            ) from exc
        except docker.errors.DockerException as exc:
            raise ProvisioningError(
                f"Docker daemon indisponível: {exc}",
                status=grpc.StatusCode.UNAVAILABLE,
            ) from exc

        if egress_network:
            try:
                egress = client.networks.get(egress_network)
                egress.connect(container)
            except docker.errors.DockerException as exc:
                try:
                    container.remove(force=True)
                except docker.errors.DockerException:
                    pass
                raise ProvisioningError(
                    f"Falha ao conectar container à rede de egress "
                    f"{egress_network}: {exc}",
                    status=grpc.StatusCode.FAILED_PRECONDITION,
                ) from exc

        # `run(detach=True)` retorna assim que o container é iniciado; um
        # reload garante que o status devolvido reflita o estado real.
        container.reload()

        return ProvisionResult(
            container_id=container.id,
            port=port,
            network=network.name,
            image=image,
            status=container.status,
            created=True,
            mqtt_topic=mqtt_topic_for(app_id),
        )

    raise ProvisioningError(
        "Não foi possível alocar uma porta após várias tentativas",
        status=grpc.StatusCode.RESOURCE_EXHAUSTED,
    )
