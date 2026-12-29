"""Testes estáticos do roteamento ops no gateway Compose/Kubernetes (#459)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[4]
COMPOSE_NGINX = ROOT / "linx_core" / "gateway" / "nginx.conf"
K8S_GATEWAY = ROOT / "infra" / "kubernetes" / "base" / "api-gateway.yaml"


def _locations(config: str) -> list[tuple[str, str, int]]:
    """Lista (modificador, path, posição) dos blocos location do nginx."""
    pattern = re.compile(r"location\s+(?:(=|\^~|~\*|~)\s+)?(\S+)\s*\{")
    return [
        (match.group(1) or "", match.group(2), match.start())
        for match in pattern.finditer(config)
    ]


def _block_for(config: str, modifier: str, path: str) -> str:
    pattern = re.compile(
        r"location\s+"
        + re.escape(modifier)
        + r"\s+"
        + re.escape(path)
        + r"\s*\{"
    )
    match = pattern.search(config)
    assert match is not None, (modifier, path)
    start = match.end()
    depth = 1
    index = start
    while depth > 0:
        char = config[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        index += 1
    end = index - 1
    return config[start:end]


def _k8s_nginx_config() -> str:
    docs = [
        doc
        for doc in yaml.safe_load_all(K8S_GATEWAY.read_text())
        if doc and doc.get("kind") == "ConfigMap"
    ]
    config_map = next(
        doc for doc in docs if doc["metadata"]["name"] == "api-gateway-config"
    )
    return config_map["data"]["nginx.conf"]


def test_compose_ops_route_to_control_api_with_limit_req_and_ext_preserved():
    config = COMPOSE_NGINX.read_text()
    assert "limit_req_zone" in config
    locations = _locations(config)
    by_path = {
        path: (modifier, position) for modifier, path, position in locations
    }

    assert by_path["/api/v1/ops"][0] == "="
    assert by_path["/api/v1/ops/"][0] == "^~"
    assert by_path["/api/v1/ext/"][0] == "^~"

    for modifier, path in (("=", "/api/v1/ops"), ("^~", "/api/v1/ops/")):
        block = _block_for(config, modifier, path)
        assert "set $upstream control_api:8000;" in block
        assert "limit_req zone=control_plane" in block
        assert "proxy_pass http://$upstream;" in block

    # Ext e tenant continuam preservados; ops não pode capturá-los.
    assert by_path["/api/v1/ext/"][1] < by_path["/api/v1/ops/"][1]
    assert by_path["^/api/v1/tenant/[^/]+/applications(/|$)"][0] == "~"
    tenant_apps = _block_for(
        config, "~", "^/api/v1/tenant/[^/]+/applications(/|$)"
    )
    assert "control_api:8000" in tenant_apps
    invite = _block_for(config, "~", "^/api/v1/tenant/[^/]+/invite/?$")
    assert "identity_api:8000" in invite
    catch_all = next(
        position
        for modifier, path, position in locations
        if modifier == "" and path == "/"
    )
    assert by_path["/api/v1/ops/"][1] < catch_all


def test_k8s_ops_route_to_control_api_with_limit_req_and_ext_preserved():
    config = _k8s_nginx_config()
    assert "limit_req_zone" in config.split("server {", 1)[0]
    locations = _locations(config)
    by_path = {
        path: (modifier, position) for modifier, path, position in locations
    }

    assert by_path["/api/v1/ops"][0] == "="
    assert by_path["/api/v1/ops/"][0] == "^~"
    assert by_path["/api/v1/ext/"][0] == "^~"

    for modifier, path in (("=", "/api/v1/ops"), ("^~", "/api/v1/ops/")):
        block = _block_for(config, modifier, path)
        assert "control-api.linx.svc.cluster.local:8000" in block
        assert "limit_req zone=control_plane" in block

    ext_block = _block_for(config, "^~", "/api/v1/ext/")
    assert "integration-edge.linx.svc.cluster.local:8000" in ext_block
    assert "proxy_buffering off" in ext_block
    assert by_path["/api/v1/ext/"][1] < by_path["/api/v1/ops/"][1]

    tenant_block = _block_for(
        config, "~", "^/api/v1/tenant/[^/]+/(applications|jobs|members)(/|$)"
    )
    assert "control-api.linx.svc.cluster.local:8000" in tenant_block
    invite_block = _block_for(config, "~", "^/api/v1/tenant/[^/]+/invite(/|$)")
    assert "identity-api.linx.svc.cluster.local:8000" in invite_block
    catch_all = next(
        position
        for modifier, path, position in locations
        if modifier == "" and path == "/"
    )
    assert by_path["/api/v1/ops/"][1] < catch_all
