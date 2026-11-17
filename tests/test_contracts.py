"""The simulator and the API must keep producing data that matches contracts/."""

import json
from datetime import UTC, datetime
from pathlib import Path

import jsonschema

from conftest import make_position
from simulate import TRUCKS, build_report

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def _schema(name):
    return json.loads((CONTRACTS / name).read_text())


def test_simulator_output_matches_position_contract():
    schema = _schema("position.schema.json")
    now = datetime.now(UTC)
    for truck in TRUCKS:
        for tick in (0, 15, 25, 40):
            jsonschema.validate(build_report(truck, tick, now, {}), schema)


def test_api_alerts_match_alert_contract(client):
    schema = _schema("alert.schema.json")
    client.post("/positions", json=make_position(connected=False, lat=None, lon=None))
    for alert in client.get("/alerts").json():
        jsonschema.validate(alert, schema)
