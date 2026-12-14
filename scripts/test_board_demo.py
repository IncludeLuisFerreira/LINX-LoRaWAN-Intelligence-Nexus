"""Testes das funções puras do script de demo de boards."""

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).parent / "board_demo.py"
_spec = importlib.util.spec_from_file_location("board_demo", _SCRIPT)
board_demo = importlib.util.module_from_spec(_spec)
sys.modules["board_demo"] = board_demo
_spec.loader.exec_module(board_demo)


def _template():
    return {
        "title": "Thermostats",
        "name": "Thermostats",
        "configuration": {
            "widgets": {
                "table": {
                    "typeFullFqn": "system.cards.entities_table",
                    "config": {
                        "title": "Thermostats",
                        "datasources": [
                            {
                                "entityAliasId": "old-alias",
                                "dataKeys": [
                                    {"name": "temperature",
                                     "type": "timeseries"},
                                    {"name": "humidity",
                                     "type": "timeseries"},
                                    {"name": "active", "type": "attribute"},
                                ],
                            }
                        ],
                    },
                },
                "temp": {
                    "typeFullFqn": "system.time_series_chart",
                    "config": {
                        "title": "Temperature",
                        "datasources": [
                            {
                                "entityAliasId": "old-alias",
                                "dataKeys": [
                                    {"name": "temperature",
                                     "type": "timeseries"}
                                ],
                                "latestDataKeys": [{"name": "threshold"}],
                            }
                        ],
                    },
                },
                "hum": {
                    "typeFullFqn": "system.time_series_chart",
                    "config": {
                        "title": "Humidity",
                        "datasources": [
                            {
                                "entityAliasId": "old-alias",
                                "dataKeys": [
                                    {"name": "humidity",
                                     "type": "timeseries"}
                                ],
                            }
                        ],
                    },
                },
                "map": {
                    "typeFullFqn": "system.map",
                    "config": {"datasources": []},
                },
            },
            "states": {
                "default": {
                    "name": "Thermostats",
                    "root": True,
                    "layouts": {
                        "main": {
                            "widgets": {
                                "table": {"sizeX": 1, "sizeY": 1,
                                          "row": 0, "col": 0},
                                "temp": {"sizeX": 1, "sizeY": 1,
                                         "row": 1, "col": 0},
                                "hum": {"sizeX": 1, "sizeY": 1,
                                        "row": 1, "col": 1},
                                "map": {"sizeX": 1, "sizeY": 1,
                                        "row": 2, "col": 0},
                            },
                            "gridSettings": {"columns": 24},
                        }
                    },
                }
            },
            "entityAliases": {
                "old-alias": {
                    "id": "old-alias",
                    "alias": "Thermostats",
                    "filter": {"type": "deviceType"},
                }
            },
            "filters": {"x": {}},
            "timewindow": {},
            "settings": {},
        },
        "resources": {},
    }


def test_dashboard_prunes_widgets_and_rewrites_alias():
    dash = board_demo.build_dashboard(
        _template(), "LINX demo", "aabbccddeeff0011", "device-uuid"
    )
    assert dash["resources"] == []

    widgets = dash["configuration"]["widgets"]
    assert len(widgets) == 3
    assert all(isinstance(key, str) and len(key) == 36 for key in widgets)
    assert dash["title"] == "LINX demo"
    assert dash["name"] == "LINX demo"

    aliases = dash["configuration"]["entityAliases"]
    assert len(aliases) == 1
    alias = next(iter(aliases.values()))
    assert alias["filter"] == {
        "type": "singleEntity",
        "resolveMultiple": False,
        "singleEntity": {"entityType": "DEVICE", "id": "device-uuid"},
    }
    for widget in widgets.values():
        for source in widget["config"]["datasources"]:
            assert source["entityAliasId"] == alias["id"]

    temp = next(w for w in widgets.values()
                if w["config"]["title"] == "Temperatura")
    table = next(w for w in widgets.values()
                 if w["config"]["title"] == "Leituras recentes")
    assert "latestDataKeys" not in temp["config"]["datasources"][0]
    assert [k["name"] for k in
            table["config"]["datasources"][0]["dataKeys"]] == [
        "temperature",
        "humidity",
    ]


def test_dashboard_layout_has_final_widgets_only():
    dash = board_demo.build_dashboard(
        _template(), "LINX demo", "aabbccddeeff0011", "device-uuid"
    )
    assert set(dash["configuration"]["states"]) == {"default"}
    layout = dash["configuration"]["states"]["default"]["layouts"]["main"]
    widgets = dash["configuration"]["widgets"]
    assert set(layout["widgets"]) == set(widgets)
    table_id = next(k for k, w in widgets.items()
                    if w["config"]["title"] == "Leituras recentes")
    temp_id = next(k for k, w in widgets.items()
                   if w["config"]["title"] == "Temperatura")
    assert layout["widgets"][table_id]["sizeX"] == 24
    assert layout["widgets"][temp_id]["row"] == 6


def test_uplink_payload_is_valid_and_numeric():
    payload = board_demo.uplink_payload(
        "app-1", "aabbccddeeff0011", temperature=24.2, humidity=58
    )
    assert payload["deviceInfo"] == {
        "devEui": "aabbccddeeff0011",
        "applicationId": "app-1",
    }
    assert payload["object"]["temperature"] == 24.2
    assert payload["object"]["humidity"] == 58
    assert payload["object"]["simulated"] is True
    assert isinstance(payload["time"], str)
