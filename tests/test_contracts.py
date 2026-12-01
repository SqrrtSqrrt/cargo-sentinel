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


def test_attack_and_honest_trucks_match_position_contract():
    from simulate import ATTACK_TRUCKS, HONEST_FLEET

    schema = _schema("position.schema.json")
    now = datetime.now(UTC)
    for truck in ATTACK_TRUCKS + HONEST_FLEET[:3]:
        run_state = {}
        for tick in range(0, 40, 3):
            report = build_report(truck, tick, now, run_state, signing_secret="test-secret")
            if report is not None:  # a vanished tracker sends nothing
                jsonschema.validate(report, schema)


def test_every_alert_type_matches_alert_contract():
    from app import agent, rules

    schema = _schema("alert.schema.json")
    assert set(schema["properties"]["type"]["enum"]) == set(agent.TEMPLATES)

    far = {"network_lat": -28.2, "network_lon": 153.4}
    gap = {"network_lat": -31.10027, "network_lon": 152.84971, "network_radius_m": 10_000}
    silent = {"connected": False, "lat": None, "lon": None}
    state = rules.TruckState()
    alerts = [
        rules.evaluate(make_position(_mock=far)),
        rules.evaluate(
            make_position(_mock={"outage_in_area": False}, timestamp="2026-11-20T03:00:00Z"),
            0,
            state,
        ),
        rules.evaluate(make_position(**silent)),
        rules.evaluate(make_position(**silent, _mock={"outage_in_area": True})),
        rules.check_integrity(make_position(), rules.TruckState(), "+61499999999"),
    ]
    gap_state = rules.TruckState()
    rules.evaluate(make_position(lat=-31.10027, lon=152.84971, _mock=gap), 0, gap_state)
    alerts.append(
        rules.evaluate(
            make_position(**silent, timestamp="2026-11-20T03:01:00Z", _mock=gap), 0, gap_state
        )
    )
    for minute in (1, 2):
        alerts.append(
            rules.evaluate(
                make_position(_mock={}, timestamp=f"2026-11-20T03:0{minute}:00Z"), 0, state
            )
        )
    alerts.append(
        rules.evaluate(make_position(_mock={"network_lat": -28.036, "network_lon": 153.4}))
    )
    device_state = rules.TruckState()
    with_imei = {"network_lat": -28.0, "network_lon": 153.4, "imei": "356938035643809"}
    rules.evaluate(make_position(_mock=with_imei), 0, device_state)
    swapped = {**with_imei, "imei": "351111111111111"}
    alerts.append(
        rules.evaluate(
            make_position(_mock=swapped, timestamp="2026-11-20T04:00:00Z"), 0, device_state
        )
    )
    seen = set()
    for i, alert in enumerate(a for a in alerts if a):
        jsonschema.validate({**alert, "id": i + 1}, schema)
        seen.add(alert["type"])
    assert seen == set(schema["properties"]["type"]["enum"])


def test_server_fleet_registry_matches_the_demo_trucks():
    from app import fleet

    assert {t["id"]: t["phone"] for t in TRUCKS} == fleet.PRELOADED


def test_simulator_and_backend_sign_the_same_fields():
    from app import fleet
    from simulate import canonical

    now = datetime(2026, 11, 20, 3, 0, 0, 123456, tzinfo=UTC)
    for truck in TRUCKS:
        for tick in (0, 15, 25, 40):
            report = build_report(truck, tick, now, {})
            assert canonical(report) == fleet.canonical(report)
    no_fix = {**make_position(lat=None, lon=None), "fix": False, "seq": 3}
    assert canonical(no_fix) == fleet.canonical(no_fix)


def test_simulator_events_match_connectivity_event_contract():
    from simulate import connectivity_event

    schema = _schema("connectivity-event.schema.json")
    report = build_report(TRUCKS[2], 25, datetime.now(UTC), {})
    assert report["connected"] is False
    jsonschema.validate(connectivity_event(report), schema)
    fixture = Path(__file__).parent / "fixtures" / "telstra" / "event_disconnected.json"
    jsonschema.validate(json.loads(fixture.read_text()), schema)
