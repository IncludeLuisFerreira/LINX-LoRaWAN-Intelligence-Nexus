#!/usr/bin/env python3
"""Demo ponta a ponta: LINX -> ThingsBoard com dashboard provisionado.

Roda como a conta admin do LINX e executa, de forma idempotente:

1. login no LINX e escolha do tenant;
2. garantia da aplicação, do sensor (``dev_eui``) e do perfil;
3. provisionamento do device + dashboard no ThingsBoard (via REST);
4. criação/atualização da integração ``thingsboard`` no LINX;
5. loop de uplinks MQTT até ``Ctrl+C``.

Somente stdlib. Variáveis reconhecidas (todas com default de demo):
LINX_URL, LINX_ADMIN_EMAIL, LINX_ADMIN_PASSWORD, LINX_TENANT_NAME,
LINX_APP_NAME, LINX_DEV_EUI, TB_URL, TB_INTERNAL_URL, TB_USER,
TB_PASSWORD, TB_DASHBOARD_NAME, TB_TEMPLATE_DASHBOARD, INTERVAL,
MQTT_CONTAINER, INFRA_ENV.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE = uuid.UUID("9c8f5f3e-3ad4-4f5f-9f6a-3a2b1c0d9e8f")
DEMO_KEYS = ("temperature", "humidity")


class DemoError(RuntimeError):
    """Falha de setup ou de comunicação com LINX/ThingsBoard."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def uplink_payload(
    app_id: str,
    dev_eui: str,
    *,
    temperature: float | None = None,
    humidity: float | None = None,
) -> dict:
    """Payload ChirpStack-compatível com ruído leve para o gráfico andar."""
    tick = time.time()
    return {
        "deviceInfo": {"devEui": dev_eui, "applicationId": app_id},
        "object": {
            "temperature": round(
                temperature if temperature is not None else 23.5
                + (tick % 7) * 0.3,
                1,
            ),
            "humidity": int(
                humidity if humidity is not None else 58 + (tick % 11)
            ),
            "simulated": True,
        },
        "time": _now_iso(),
        "rxInfo": [{"rssi": -72, "snr": 7.5}],
    }


def _pick(widgets: dict, predicate) -> tuple[str, dict] | None:
    for key, widget in widgets.items():
        if predicate(widget):
            return key, widget
    return None


def _data_key_names(widget: dict) -> set[str]:
    names: set[str] = set()
    for source in widget.get("config", {}).get("datasources", []):
        for key in source.get("dataKeys") or []:
            names.add(str(key.get("name")))
    return names


def build_dashboard(
    template: dict, name: str, dev_eui: str, device_id: str
) -> dict:
    """Clona o template (ex.: Thermostats) e o reduz ao device da demo."""
    dashboard = copy.deepcopy(template)
    for field in ("id", "createdTime", "tenantId", "version", "customerId"):
        dashboard.pop(field, None)
    dashboard["title"] = name
    dashboard["name"] = name
    dashboard["assignedCustomers"] = []
    dashboard["resources"] = []

    config = dashboard.setdefault("configuration", {})
    widgets = config.get("widgets") or {}
    table = _pick(
        widgets,
        lambda w: w.get("typeFullFqn") == "system.cards.entities_table",
    )
    charts = [
        (key, widget)
        for key, widget in widgets.items()
        if widget.get("typeFullFqn") == "system.time_series_chart"
    ]
    temp = next(
        (item for item in charts if "temperature" in _data_key_names(item[1])),
        charts[0] if charts else None,
    )
    hum = next(
        (item for item in charts if "humidity" in _data_key_names(item[1])),
        charts[1] if len(charts) > 1 else None,
    )
    if table is None or temp is None or hum is None:
        raise DemoError(
            "dashboard template sem entities_table/time_series_chart; "
            "ajuste TB_TEMPLATE_DASHBOARD"
        )

    alias_id = str(uuid.uuid5(NAMESPACE, f"linx-board:{dev_eui}"))
    config["entityAliases"] = {
        alias_id: {
            "id": alias_id,
            "alias": f"LINX {dev_eui}",
            "filter": {
                "type": "singleEntity",
                "resolveMultiple": False,
                "singleEntity": {"entityType": "DEVICE", "id": device_id},
            },
        }
    }
    config["filters"] = {}

    selected = {
        "table": copy.deepcopy(table[1]),
        "temp": copy.deepcopy(temp[1]),
        "hum": copy.deepcopy(hum[1]),
    }
    titles = {"table": "Leituras recentes", "temp": "Temperatura",
              "hum": "Umidade"}
    widget_ids = {
        role: str(uuid.uuid5(NAMESPACE, f"{dev_eui}:{role}"))
        for role in selected
    }
    renamed: dict[str, dict] = {}
    for role, widget in selected.items():
        widget["id"] = widget_ids[role]
        widget["config"]["title"] = titles[role]
        for source in widget["config"].get("datasources", []):
            source["entityAliasId"] = alias_id
            if role == "table":
                keys = source.get("dataKeys") or []
                source["dataKeys"] = [
                    item for item in keys
                    if str(item.get("name")) in DEMO_KEYS
                ]
            else:
                wanted = "temperature" if role == "temp" else "humidity"
                keys = source.get("dataKeys") or []
                source["dataKeys"] = [
                    item for item in keys if str(item.get("name")) == wanted
                ]
            source.pop("latestDataKeys", None)
        if role == "table":
            settings = widget["config"].setdefault("settings", {})
            settings["entitiesTitle"] = "Leituras recentes"
            settings["entityNameColumnTitle"] = "Sensor"
        renamed[widget_ids[role]] = widget
    config["widgets"] = renamed

    old_states = config.get("states") or {}
    default = old_states.get("default") or {}
    # O template traz estados extras (map/chart) com widgets removidos; um
    # estado órfão deixa o dashboard em branco na UI.
    config["states"] = {"default": default}
    default["name"] = name
    default["root"] = True
    layouts = default.setdefault("layouts", {})
    main = layouts.setdefault("main", {})
    main["widgets"] = {
        widget_ids["table"]: {
            "sizeX": 24, "sizeY": 6, "row": 0, "col": 0
        },
        widget_ids["temp"]: {
            "sizeX": 12, "sizeY": 10, "row": 6, "col": 0
        },
        widget_ids["hum"]: {
            "sizeX": 12, "sizeY": 10, "row": 6, "col": 12
        },
    }
    grid = main.setdefault("gridSettings", {})
    grid["columns"] = 24

    window = config.setdefault("timewindow", {})
    realtime = window.setdefault("realtime", {})
    realtime.update({"realtimeType": 1, "interval": 5000,
                     "timewindowMs": 3600000})
    settings = config.setdefault("settings", {})
    settings["stateControllerId"] = "default"
    return dashboard


def request_json(
    method: str,
    url: str,
    data: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
):
    body = None if data is None else json.dumps(data).encode("utf-8")
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise DemoError(
            f"{method} {url} -> HTTP {exc.code}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise DemoError(f"{method} {url} indisponível: {exc}") from exc


def env_get(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


class Demo:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.linx_base = args.linx_url.rstrip("/")
        self.tb_base = args.tb_url.rstrip("/")
        self.linx_token = ""
        self.tb_token = ""
        self.tenant_id = ""
        self.app_id = ""
        self.device_id = ""
        self.tb_device_id = ""
        self.dashboard_id = ""
        self.mqtt_container = ""

    # LINX ---------------------------------------------------------------
    def linx_login(self) -> None:
        data = request_json(
            "POST",
            f"{self.linx_base}/api/v1/auth/login",
            {"email": self.args.linx_email,
             "password": self.args.linx_password},
        )
        self.linx_token = data["access_token"]

    def linx(self, method: str, path: str, data=None):
        return request_json(
            method, f"{self.linx_base}{path}", data,
            headers={"Authorization": f"Bearer {self.linx_token}"},
        )

    def ensure_tenant(self) -> None:
        tenants = self.linx("GET", "/api/v1/tenant")
        if not tenants:
            raise DemoError("nenhum tenant encontrado para o admin")
        chosen = None
        if self.args.tenant_name:
            chosen = next(
                (t for t in tenants if t["name"] == self.args.tenant_name),
                None,
            )
            if chosen is None:
                raise DemoError(
                    f"tenant {self.args.tenant_name!r} não encontrado"
                )
        else:
            chosen = tenants[0]
            if len(tenants) > 1:
                print(f"[warn] {len(tenants)} tenants; usando "
                      f"{chosen['name']!r} (defina LINX_TENANT_NAME)")
        self.tenant_id = chosen["id"]

    def ensure_app(self) -> None:
        apps = self.linx(
            "GET", f"/api/v1/tenant/{self.tenant_id}/applications"
        )
        app = next(
            (a for a in apps if a["name"] == self.args.app_name), None
        )
        if app is None:
            app = self.linx(
                "POST",
                f"/api/v1/tenant/{self.tenant_id}/applications",
                {"name": self.args.app_name, "description": "demo boards"},
            )
            print(f"[linx] aplicação criada: {app['name']}")
        self.app_id = app["id"]

    def ensure_device(self) -> None:
        devices = self.linx("GET", f"/api/v1/devices?app_id={self.app_id}")
        device = next(
            (d for d in devices if d["dev_eui"] == self.args.dev_eui), None
        )
        if device is None:
            profiles = self.linx("GET", "/api/v1/device-profile/")
            if not profiles:
                raise DemoError(
                    "sem device profile; crie um perfil no LINX antes"
                )
            device = self.linx(
                "POST",
                "/api/v1/devices",
                {
                    "dev_eui": self.args.dev_eui,
                    "app_id": self.app_id,
                    "join_eui": "0000000000000001",
                    "app_key": secrets.token_hex(16),
                    "device_profile_id": profiles[0]["id"],
                    "nickname": "Sensor demo LINX",
                },
            )
            print(f"[linx] sensor criado: {device['dev_eui']}")
        self.device_id = device["id"]

    # ThingsBoard --------------------------------------------------------
    def tb_login(self) -> None:
        data = request_json(
            "POST",
            f"{self.tb_base}/api/auth/login",
            {"username": self.args.tb_user,
             "password": self.args.tb_password},
        )
        self.tb_token = data["token"]

    def tb(self, method: str, path: str, data=None):
        return request_json(
            method, f"{self.tb_base}{path}", data,
            headers={"X-Authorization": f"Bearer {self.tb_token}"},
        )

    def ensure_tb_device(self) -> tuple[str, str]:
        name = self.args.dev_eui
        query = urllib.parse.quote(name)
        try:
            device = self.tb(
                "GET", f"/api/tenant/devices?deviceName={query}"
            )
        except DemoError:
            device = self.tb(
                "POST", "/api/device", {"name": name, "type": "default"}
            )
            print(f"[tb] device criado: {name}")
        self.tb_device_id = device["id"]["id"]
        credentials = self.tb(
            "GET", f"/api/device/{self.tb_device_id}/credentials"
        )
        return self.tb_device_id, credentials["credentialsId"]

    def _dashboards(self) -> list[dict]:
        data = self.tb(
            "GET", "/api/tenant/dashboards?pageSize=100&page=0"
        )
        return data.get("data") or []

    def ensure_dashboard(self) -> None:
        dashboards = self._dashboards()
        existing = next(
            (d for d in dashboards if d.get("title") == self.args.dashboard),
            None,
        )
        if existing is not None:
            template = self.tb("GET", f"/api/dashboard/{existing['id']['id']}")
            dashboard = build_dashboard(
                template, self.args.dashboard, self.args.dev_eui,
                self.tb_device_id,
            )
            dashboard["id"] = existing["id"]
            dashboard["version"] = existing.get("version", 1)
            dashboard["createdTime"] = existing.get("createdTime")
        else:
            template_id = None
            for dash in dashboards:
                if dash.get("title") == self.args.template:
                    template_id = dash["id"]["id"]
                    break
            if template_id is None:
                for dash in dashboards:
                    template_id = dash["id"]["id"]
                    break
            if template_id is None:
                raise DemoError(
                    "nenhum dashboard template no ThingsBoard; "
                    "suba com os dados de exemplo (tb-postgres)"
                )
            template = self.tb("GET", f"/api/dashboard/{template_id}")
            dashboard = build_dashboard(
                template, self.args.dashboard, self.args.dev_eui,
                self.tb_device_id,
            )

        saved = self.tb("POST", "/api/dashboard", dashboard)
        self.dashboard_id = saved["id"]["id"]
        print(f"[tb] dashboard pronto: {self.args.dashboard}")

    # Integração + telemetria -------------------------------------------
    def ensure_integration(self, tb_token: str, base_url: str) -> None:
        path = (
            f"/api/v1/tenant/{self.tenant_id}/applications/{self.app_id}"
            "/board-integrations"
        )
        payload = {
            "kind": "thingsboard",
            "enabled": True,
            "config": {"base_url": base_url, "mode": "device_token"},
            "credentials": {
                "device_tokens": {self.args.dev_eui: tb_token}
            },
        }
        integrations = self.linx("GET", path)
        current = next(
            (i for i in integrations if i["kind"] == "thingsboard"), None
        )
        if current is None:
            self.linx("POST", path, payload)
            print("[linx] integração thingsboard criada")
        else:
            self.linx(
                "PATCH", f"{path}/{current['id']}",
                {"config": payload["config"],
                 "credentials": payload["credentials"],
                 "enabled": True},
            )
            print("[linx] integração thingsboard atualizada")

    def _find_mosquitto(self) -> str:
        if self.args.mqtt_container:
            return self.args.mqtt_container
        out = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, check=True,
        ).stdout
        names = [n for n in out.splitlines() if "mosquitto" in n]
        if not names:
            raise DemoError("container mosquitto não encontrado")
        return names[0]

    def _mqtt_credentials(self) -> tuple[str, str]:
        env_path = Path(self.args.infra_env)
        user = env_get(env_path, "MQTT_CHIRPSTACK_USER") or "chirpstack"
        password = env_get(env_path, "MQTT_CHIRPSTACK_PASSWORD") or ""
        return user, password

    def publish(self, app_id: str, dev_eui: str) -> None:
        user, password = self._mqtt_credentials()
        payload = json.dumps(
            uplink_payload(app_id, dev_eui), separators=(",", ":")
        )
        result = subprocess.run(
            [
                "docker", "exec", self.mqtt_container,
                "mosquitto_pub",
                "-h", "localhost", "-p", "8883",
                "--cafile", "/mosquitto/certs/ca.crt",
                "-u", user, "-P", password, "-q", "1",
                "-t", f"application/{app_id}/device/{dev_eui}/event/up",
                "-m", payload,
            ],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise DemoError(
                "mosquitto_pub falhou: " + (result.stderr or "")[:200]
            )

    def last_delivery(self) -> str:
        path = (
            f"/api/v1/tenant/{self.tenant_id}/applications/{self.app_id}"
            "/board-integrations"
        )
        integrations = self.linx("GET", path)
        current = next(
            (i for i in integrations if i["kind"] == "thingsboard"), None
        )
        if current is None:
            return "sem integração"
        deliveries = self.linx(
            "GET", f"{path}/{current['id']}/deliveries?limit=1"
        )
        if not deliveries:
            return "sem entregas"
        return deliveries[0]["status"]

    def setup(self) -> None:
        self.linx_login()
        self.ensure_tenant()
        self.ensure_app()
        self.ensure_device()
        self.tb_login()
        _, tb_token = self.ensure_tb_device()
        self.ensure_dashboard()
        internal = self.args.tb_internal_url.rstrip("/")
        self.ensure_integration(tb_token, internal)
        self.mqtt_container = self._find_mosquitto()

        print("\n=== demo pronta ===")
        print(f"LINX dashboard: {self.args.linx_frontend_url.rstrip('/')}"
              f"/dashboard/{self.app_id}")
        print("LINX devices: " + self.args.linx_frontend_url.rstrip("/")
              + "/devices")
        print(f"ThingsBoard: {self.tb_base}/dashboards/{self.dashboard_id}")
        print(f"sensor: {self.args.dev_eui}  app: {self.app_id}")
        print("Ctrl+C para encerrar o loop.\n")

    def run(self) -> None:
        if self.args.once:
            self.publish(self.app_id, self.args.dev_eui)
            time.sleep(3)
            print("última entrega:", self.last_delivery())
            return
        count = 0
        try:
            while True:
                self.publish(self.app_id, self.args.dev_eui)
                count += 1
                status = ""
                if count % 5 == 1:
                    time.sleep(1.5)
                    status = f" | entrega: {self.last_delivery()}"
                print(f"[{count}] uplink enviado{status}")
                time.sleep(self.args.interval)
        except KeyboardInterrupt:
            print("\nloop encerrado")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linx-url", default=os.getenv(
        "LINX_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--linx-email", default=os.getenv(
        "LINX_ADMIN_EMAIL", "admin@linx.dev"))
    parser.add_argument("--linx-password", default=os.getenv(
        "LINX_ADMIN_PASSWORD", "admin12345"))
    parser.add_argument("--tenant-name", default=os.getenv(
        "LINX_TENANT_NAME", ""))
    parser.add_argument("--app-name", default=os.getenv(
        "LINX_APP_NAME", "sensores de luminosidade"))
    parser.add_argument("--dev-eui", default=os.getenv(
        "LINX_DEV_EUI", "aabbccddeeff0011"))
    parser.add_argument("--tb-url", default=os.getenv(
        "TB_URL", "http://127.0.0.1:9090"))
    parser.add_argument("--tb-internal-url", default=os.getenv(
        "TB_INTERNAL_URL", os.getenv("TB_URL", "http://127.0.0.1:9090")))
    parser.add_argument("--tb-user", default=os.getenv(
        "TB_USER", "tenant@thingsboard.org"))
    parser.add_argument("--tb-password", default=os.getenv(
        "TB_PASSWORD", "tenant"))
    parser.add_argument("--dashboard", default=os.getenv(
        "TB_DASHBOARD_NAME", "LINX Demo"))
    parser.add_argument("--template", default=os.getenv(
        "TB_TEMPLATE_DASHBOARD", "Thermostats"))
    parser.add_argument("--linx-frontend-url", default=os.getenv(
        "LINX_FRONTEND_URL", "http://127.0.0.1:8088"))
    parser.add_argument("--interval", type=float, default=float(
        os.getenv("INTERVAL", "3")))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--mqtt-container", default=os.getenv(
        "MQTT_CONTAINER", ""))
    parser.add_argument("--infra-env", default=os.getenv(
        "INFRA_ENV", str(ROOT / "infra" / ".env")))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    demo = Demo(args)
    try:
        demo.setup()
        demo.run()
    except DemoError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
