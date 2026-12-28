#!/usr/bin/env python3
"""Guarda estática da topologia de mensageria.

Regras verificadas:
1. Existe exatamente uma definição de broker RabbitMQ nos compose.
2. Essa definição está em ``infra/docker-compose.base.yml``.
3. O stack base declara a rede ``linx-network`` como externa e com nome
   parametrizável por ``LINX_NETWORK``.
4. Compose fora do base não usam credenciais ``RABBITMQ_DEFAULT_*``.

A ferramenta não sobe containers: lê os arquivos ``docker-compose*.yml``
de forma tolerante aos tags do Docker Compose (``!override``, ``!reset``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

BASE_COMPOSE = Path("infra/docker-compose.base.yml")
INGRESS_COMPOSE = Path("infra/docker-compose.yml")
MOSQUITTO_CONF = Path("infra/configuration/mosquitto/config/mosquitto.conf")
ROUTING_STACK = Path("tests/integration/telemetry/docker-compose.stack.yml")
SCAN_DIRS = ("infra", "linx_core", "deploy", "client", "tests")
SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
}
NETWORK = "linx-network"
EXPECTED_NETWORK_NAME = "${LINX_NETWORK:-linx-network}"


class ComposeLoader(yaml.SafeLoader):
    """SafeLoader que aceita os tags customizados do Docker Compose."""


def _ignore_unknown_tag(loader: yaml.SafeLoader, node: yaml.Node) -> None:
    """Retorna ``None`` para tags desconhecidos (``!override``, ``!reset``)."""
    return None


# ``None`` registra um construtor fallback para qualquer tag não mapeado.
ComposeLoader.add_constructor(None, _ignore_unknown_tag)


def repo_root() -> Path:
    """Raiz do repositório, calculada a partir deste arquivo."""
    return Path(__file__).resolve().parents[1]


def compose_files(root: Path) -> list[Path]:
    """Arquivos compose relevantes, sem duplicatas e sem diretórios ignorados."""
    found: set[Path] = set()
    for name in SCAN_DIRS:
        directory = root / name
        if not directory.is_dir():
            continue
        for pattern in ("docker-compose*.yml", "docker-compose*.yaml"):
            for path in directory.rglob(pattern):
                if SKIP_DIRS.intersection(path.parts):
                    continue
                found.add(path)
    return sorted(found)


def _load(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        data = yaml.load(file, Loader=ComposeLoader) or {}
    if not isinstance(data, dict):
        raise ValueError("a raiz do compose não é um mapa YAML")
    return data


def _services(path: Path) -> dict[str, Any]:
    services = _load(path).get("services") or {}
    return services if isinstance(services, dict) else {}


def rabbitmq_definitions(root: Path) -> list[Path]:
    """Compose que declaram um serviço com imagem ``rabbitmq:*``."""
    definitions: list[Path] = []
    for path in compose_files(root):
        for config in _services(path).values():
            if not isinstance(config, dict):
                continue
            image = config.get("image")
            if isinstance(image, str) and image.strip().startswith("rabbitmq:"):
                definitions.append(path)
                break
    return definitions


def _validate_network(base: Path) -> list[str]:
    if not base.is_file():
        return [f"rabbitmq_base_ausente: {BASE_COMPOSE} não existe"]

    data = _load(base)
    networks = data.get("networks") or {}
    network = networks.get(NETWORK) if isinstance(networks, dict) else None
    if not isinstance(network, dict):
        return [
            f"rabbitmq_rede_invalida: {BASE_COMPOSE} não declara {NETWORK}"
        ]
    if network.get("external") is not True:
        return [
            f"rabbitmq_rede_invalida: {BASE_COMPOSE} precisa de "
            f"{NETWORK}.external: true"
        ]
    if network.get("name") != EXPECTED_NETWORK_NAME:
        return [
            f"rabbitmq_rede_invalida: {BASE_COMPOSE} precisa de "
            f"{NETWORK}.name: {EXPECTED_NETWORK_NAME}"
        ]
    return []


def _validate_credentials(root: Path, base: Path) -> list[str]:
    violations: list[str] = []
    for path in compose_files(root):
        if path.resolve() == base.resolve():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            violations.append(f"compose_invalido: {path}: {exc}")
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if "RABBITMQ_DEFAULT_" in line:
                relative = path.relative_to(root)
                violations.append(
                    f"rabbitmq_credencial_default: {relative}:{lineno} "
                    "use RABBITMQ_ADMIN_USER/RABBITMQ_ADMIN_PASSWORD"
                )
    return violations




def _validate_mqtt_ingress(root: Path) -> list[str]:
    """Valida o caminho de ingestão MQTT/TLS no compose (#441)."""
    compose = root / INGRESS_COMPOSE
    conf = root / MOSQUITTO_CONF
    if not compose.is_file() and not conf.is_file():
        return []
    violations: list[str] = []
    if not compose.is_file():
        return [f"mqtt_compose_ausente: {INGRESS_COMPOSE} não existe"]
    try:
        services = _services(compose)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [f"mqtt_compose_invalido: {INGRESS_COMPOSE}: {exc}"]
    required = ("mosquitto", "chirpstack", "chirpstack-gateway-bridge")
    for name in required:
        if name not in services:
            violations.append(f"mqtt_servico_ausente: {name} em {INGRESS_COMPOSE}")
    mosquitto = services.get("mosquitto")
    if isinstance(mosquitto, dict):
        image = str(mosquitto.get("image", ""))
        if not image.startswith("eclipse-mosquitto:"):
            violations.append(
                "mqtt_imagem_invalida: mosquitto deve usar eclipse-mosquitto:*"
            )
        ports = mosquitto.get("ports") or []
        joined = " ".join(str(port) for port in ports)
        if "8883" not in joined:
            violations.append("mqtt_porta_tls: mosquitto sem porta 8883")
        if "1883:" in joined or joined.endswith("1883"):
            violations.append("mqtt_plaintext: mosquitto não pode expor 1883")
        deps = mosquitto.get("depends_on") or {}
        for dep in ("mosquitto-init", "mosquitto-dynsec-init"):
            present = dep in deps if isinstance(deps, (dict, list)) else False
            if not present:
                violations.append(
                    f"mqtt_init_ausente: mosquitto depende de {dep}"
                )
        networks = mosquitto.get("networks") or []
        if NETWORK not in networks:
            violations.append(
                f"mqtt_rede: mosquitto deve participar de {NETWORK}"
            )
    chirpstack = services.get("chirpstack")
    if isinstance(chirpstack, dict):
        env = " ".join(str(item) for item in (chirpstack.get("environment") or []))
        if "MQTT_BROKER_HOST=mosquitto" not in env:
            violations.append(
                "mqtt_chirpstack: MQTT_BROKER_HOST deve apontar para mosquitto"
            )
        if "mosquitto" not in (chirpstack.get("depends_on") or []):
            violations.append("mqtt_chirpstack: depends_on mosquitto ausente")
    bridge = services.get("chirpstack-gateway-bridge")
    if isinstance(bridge, dict):
        env = " ".join(str(item) for item in (bridge.get("environment") or []))
        if "MQTT_CHIRPSTACK_PASSWORD" not in env:
            violations.append(
                "mqtt_bridge: credencial MQTT_CHIRPSTACK_PASSWORD obrigatória"
            )
        if "mosquitto" not in (bridge.get("depends_on") or []):
            violations.append("mqtt_bridge: depends_on mosquitto ausente")
    if not conf.is_file():
        violations.append(f"mqtt_conf_ausente: {MOSQUITTO_CONF} não existe")
    else:
        text = conf.read_text(encoding="utf-8")
        active = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if "listener 8883" not in active:
            violations.append("mqtt_conf: listener 8883 obrigatório")
        if "allow_anonymous false" not in active:
            violations.append("mqtt_conf: allow_anonymous false obrigatório")
        if "listener 1883" in active:
            violations.append("mqtt_conf: listener plaintext 1883 proibido")
    routing_stack = root / ROUTING_STACK
    if routing_stack.is_file():
        try:
            routing = _services(routing_stack).get("routing")
        except (OSError, ValueError, yaml.YAMLError) as exc:
            routing = None
            violations.append(f"mqtt_stack_invalido: {exc}")
        if isinstance(routing, dict):
            env = " ".join(str(item) for item in (routing.get("environment") or []))
            if "MQTT_TLS_ENABLED=true" not in env:
                violations.append("mqtt_routing: MQTT_TLS_ENABLED=true obrigatório")
            if "MQTT_BROKER_PORT=8883" not in env:
                violations.append("mqtt_routing: MQTT_BROKER_PORT=8883 obrigatório")
    return violations


def validate(root: Path) -> list[str]:
    """Retorna a lista de violações; lista vazia significa topologia válida."""
    root = Path(root)
    base = root / BASE_COMPOSE

    try:
        definitions = rabbitmq_definitions(root)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [f"compose_invalido: {exc}"]

    violations: list[str] = []
    if len(definitions) != 1:
        listing = ", ".join(str(path.relative_to(root)) for path in definitions)
        violations.append(
            "rabbitmq_duplicata: esperado 1 broker, encontrado "
            f"{len(definitions)} ({listing or 'nenhum'})"
        )
    elif definitions[0].resolve() != base.resolve():
        violations.append(
            "rabbitmq_not_in_base: "
            f"{definitions[0].relative_to(root)} (mova para {BASE_COMPOSE})"
        )

    try:
        violations.extend(_validate_network(base))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        violations.append(f"compose_invalido: {BASE_COMPOSE}: {exc}")

    violations.extend(_validate_credentials(root, base))
    violations.extend(_validate_mqtt_ingress(root))
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verifica se existe um único broker RabbitMQ no stack base."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=repo_root(),
        help="raiz do repositório (default: raiz deste script)",
    )
    args = parser.parse_args(argv)

    violations = validate(args.root)
    if violations:
        for violation in violations:
            print(violation, file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
