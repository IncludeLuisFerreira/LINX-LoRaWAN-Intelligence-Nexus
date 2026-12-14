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
        _template(), "LINX demo", "aabbccddeeff0011"
    )
    assert dash["resources"] == []

    widgets = dash["configuration"]["widgets"]
    assert set(widgets) == {"table", "temp", "hum"}
    assert dash["title"] == "LINX demo"
    assert dash["name"] == "LINX demo"

    aliases = dash["configuration"]["entityAliases"]
    assert len(aliases) == 1
    alias = next(iter(aliases.values()))
    assert alias["filter"] == {
        "type": "entityName",
        "resolveMultiple": False,
        "entityNameFilter": "aabbccddeeff0011",
        "entityType": "DEVICE",
    }
    for widget in widgets.values():
        for source in widget["config"]["datasources"]:
            assert source["entityAliasId"] == alias["id"]

    assert "latestDataKeys" not in widgets["temp"]["config"]["datasources"][0]
    assert [k["name"] for k in
            widgets["table"]["config"]["datasources"][0]["dataKeys"]] == [
        "temperature",
        "humidity",
    ]


def test_dashboard_layout_has_final_widgets_only():
    dash = board_demo.build_dashboard(
        _template(), "LINX demo", "aabbccddeeff0011"
    )
    layout = dash["configuration"]["states"]["default"]["layouts"]["main"]
    assert set(layout["widgets"]) == {"table", "temp", "hum"}
    assert layout["widgets"]["table"]["sizeX"] == 24
    assert layout["widgets"]["temp"]["row"] == 6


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
