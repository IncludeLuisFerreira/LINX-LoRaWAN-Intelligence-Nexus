#!/usr/bin/env python3
"""Validações estáticas/semânticas da ingestão MQTT no K8s (#441)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

BASE = Path("infra/kubernetes/base")
ALLOWLIST = BASE / "network-policies-allowlist.yaml"
DEFAULT_DENY_OVERLAY = Path("infra/kubernetes/overlays/network-policies")
BRIDGE = BASE / "chirpstack-gateway-bridge.yaml"
BASICSTATION_SRC = Path(
    "infra/configuration/chirpstack-gateway-bridge/"
    "chirpstack-gateway-bridge-basicstation-au915_0.toml"
)
BOOTSTRAP = BASE / "rabbitmq-routing-bootstrap.yaml"
SECRET_IGNORES = (
    "infra/kubernetes/mosquitto-secrets.env",
    "infra/kubernetes/chirpstack-mqtt-secrets.env",
    "infra/kubernetes/gateway-bridge-secrets.env",
    "infra/kubernetes/routing-secrets.env",
    "infra/kubernetes/rabbitmq-bootstrap-secrets.env",
)
SECRET_EXAMPLES = (
    "infra/kubernetes/mosquitto-secrets.example.env",
    "infra/kubernetes/chirpstack-mqtt-secrets.example.env",
    "infra/kubernetes/gateway-bridge-secrets.example.env",
    "infra/kubernetes/routing-secrets.example.env",
    "infra/kubernetes/rabbitmq-bootstrap-secrets.example.env",
)


def _load_all(path: Path) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def _policy(docs: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for doc in docs:
        if doc.get("kind") == "NetworkPolicy" and doc["metadata"]["name"] == name:
            return doc
    return None


def _ingress_sources(policy: dict[str, Any] | None, port: int) -> set[str]:
    if not policy:
        return set()
    sources: set[str] = set()
    for rule in policy.get("spec", {}).get("ingress", []) or []:
        ports = {p.get("port") for p in rule.get("ports", []) or []}
        if port not in ports:
            continue
        for src in rule.get("from", []) or []:
            label = (src.get("podSelector") or {}).get("matchLabels") or {}
            if "app" in label:
                sources.add(label["app"])
    return sources


def _egress_targets(policy: dict[str, Any] | None, port: int) -> set[str]:
    if not policy:
        return set()
    targets: set[str] = set()
    for rule in policy.get("spec", {}).get("egress", []) or []:
        ports = {p.get("port") for p in rule.get("ports", []) or []}
        if port not in ports:
            continue
        for dst in rule.get("to", []) or []:
            label = (dst.get("podSelector") or {}).get("matchLabels") or {}
            if "app" in label:
                targets.add(label["app"])
    return targets


def validate(root: Path) -> list[str]:
    violations: list[str] = []

    # 1/2. NetworkPolicy allowlists semânticas.
    try:
        policies = _load_all(root / ALLOWLIST)
    except (OSError, yaml.YAMLError) as exc:
        return [f"np_allowlist_invalido: {exc}"]
    if "chirpstack" not in _ingress_sources(_policy(policies, "allow-ingress-redis"), 6379):
        violations.append("np_redis_sem_chirpstack: chirpstack precisa acessar redis:6379")
    if "control-api" not in _ingress_sources(
        _policy(policies, "allow-ingress-docker-provisioner"), 50052
    ):
        violations.append("np_provisioner_sem_control_api: ingress 50052")
    if "docker-provisioner" not in _egress_targets(
        _policy(policies, "allow-egress-control-api"), 50052
    ):
        violations.append("np_control_api_sem_provisioner: egress 50052")
    if "control-api" not in _ingress_sources(_policy(policies, "allow-ingress-mosquitto"), 8883):
        violations.append("np_mosquitto_sem_control_api: dynsec exige 8883")

    # 6. default-deny fora do base; opt-in em overlay.
    base_kust = (root / BASE / "kustomization.yaml").read_text(encoding="utf-8")
    if "network-policies-default-deny.yaml" in base_kust:
        violations.append("np_default_deny_no_base: use overlays/network-policies")
    if (root / BASE / "network-policies-default-deny.yaml").exists():
        violations.append("np_default_deny_no_base_dir: mova para o overlay")
    overlay_kust = root / DEFAULT_DENY_OVERLAY / "kustomization.yaml"
    deny_file = root / DEFAULT_DENY_OVERLAY / "default-deny.yaml"
    if not overlay_kust.is_file() or "default-deny.yaml" not in overlay_kust.read_text(encoding="utf-8"):
        violations.append("np_default_deny_overlay_ausente")
    if not deny_file.is_file():
        violations.append("np_default_deny_arquivo_ausente")
    else:
        deny = _load_all(deny_file)[0]
        spec = deny.get("spec", {})
        if deny.get("kind") != "NetworkPolicy" or spec.get("podSelector") != {}:
            violations.append("np_default_deny_invalido: podSelector vazio")
        if set(spec.get("policyTypes", [])) != {"Ingress", "Egress"}:
            violations.append("np_default_deny_invalido: policyTypes Ingress/Egress")

    # 5. Bootstrap RabbitMQ com secret dedicado e regex mínimo.
    try:
        boot_docs = _load_all(root / BOOTSTRAP)
    except (OSError, yaml.YAMLError) as exc:
        violations.append(f"bootstrap_invalido: {exc}")
        boot_docs = []
    job = next((d for d in boot_docs if d.get("kind") == "Job"), None)
    if job is None:
        violations.append("bootstrap_job_ausente")
    else:
        env = job.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [{}])[0].get("env", [])
        secret_refs = [
            item.get("valueFrom", {}).get("secretKeyRef", {}).get("name")
            for item in env
            if item.get("valueFrom", {}).get("secretKeyRef")
        ]
        if set(secret_refs) != {"rabbitmq-bootstrap-secrets"} or len(secret_refs) != 4:
            violations.append("bootstrap_secret_refs: use apenas rabbitmq-bootstrap-secrets (4 chaves)")
    cm = next((d for d in boot_docs if d.get("kind") == "ConfigMap"), None)
    script = (
        cm.get("data", {}).get("bootstrap-routing-user.sh", "")
        if cm else ""
    )
    if not script:
        violations.append("bootstrap_script_ausente")
    else:
        match = re.search(r"perm='(\{[^']+\})'", script)
        if not match:
            violations.append("bootstrap_perm_ausente")
        else:
            try:
                perm = json.loads(match.group(1))
                for field in ("configure", "write", "read"):
                    if perm.get(field) != r"^linx\.telemetry.*":
                        violations.append(f"bootstrap_perm_semantica: {field}")
            except json.JSONDecodeError as exc:
                violations.append(f"bootstrap_perm_json: {exc}")
        if "amq." in script or "amq.default" in script:
            violations.append("bootstrap_amq: não colidir com amq.*/amq.default")
        if '"tags":"management"' in script or "administrator" in script:
            violations.append("bootstrap_tags: usuário routing sem management")

    # 3. Segredos reais ignorados e examples versionados.
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    for ignored in SECRET_IGNORES:
        if ignored not in gitignore:
            violations.append(f"gitignore_secret: {ignored}")
    for example in SECRET_EXAMPLES:
        if not (root / example).is_file():
            violations.append(f"secret_example_ausente: {example}")

    # 4. Config BasicStation integral (inclui concentrators AU915).
    bridge_text = (root / BRIDGE).read_text(encoding="utf-8")
    try:
        docs = _load_all(root / BRIDGE)
        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        key = "chirpstack-gateway-bridge-basicstation-au915_0.toml"
        actual = cm.get("data", {}).get(key, "").strip()
        expected = (root / BASICSTATION_SRC).read_text(encoding="utf-8").strip()
        if actual != expected:
            violations.append("basicstation_toml_divergente: copie o TOML integral")
    except (OSError, yaml.YAMLError, StopIteration) as exc:
        violations.append(f"basicstation_configmap_invalido: {exc}")
    for marker in ("multi_sf", "lora_std", "[[backend.basic_station.concentrators]]"):
        if marker not in bridge_text:
            violations.append(f"basicstation_incompleto: {marker}")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    violations = validate(args.root)
    for violation in violations:
        print(violation, file=sys.stderr)
    if violations:
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
