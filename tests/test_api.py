"""End-to-end: run the full simulator scenario through the API."""

from datetime import UTC, datetime, timedelta

from conftest import make_position
from simulate import TRUCKS, build_report


def test_health(client):
    body = client.get("/").json()
    assert body["status"] == "ok"
    assert body["telstra_mode"] == "mock"


def test_full_demo_scenario(client):
    start = datetime.now(UTC)
    frozen: dict = {}
    for tick in range(60):
        for truck in TRUCKS:
            report = build_report(truck, tick, start + timedelta(minutes=tick), frozen)
            assert client.post("/positions", json=report).status_code == 200

    alerts = client.get("/alerts").json()
    by_truck = {}
    for a in alerts:
        by_truck.setdefault(a["truck_id"], set()).add(a["type"])

    assert "TRK-001" not in by_truck
    assert "GPS_SPOOFING" in by_truck["TRK-002"]
    assert by_truck["TRK-003"] == {"JAMMING_SUSPECTED"}
    assert by_truck["TRK-004"] == {"KNOWN_OUTAGE"}

    stats = client.get("/stats").json()
    assert stats["alerts_raised"] == 3
    assert stats["false_alarms_avoided"] == 1
    assert stats["signal_losses"] == 2


def test_same_incident_is_not_duplicated(client):
    jam = make_position(connected=False, lat=None, lon=None)
    first = client.post("/positions", json=jam).json()
    second = client.post("/positions", json=jam).json()
    assert first["new"] is True
    assert second["new"] is False
    assert len(client.get("/alerts").json()) == 1


def test_reset_clears_state(client):
    client.post("/positions", json=make_position(connected=False, lat=None, lon=None))
    client.post("/reset")
    assert client.get("/alerts").json() == []
    assert client.get("/trucks").json() == []
