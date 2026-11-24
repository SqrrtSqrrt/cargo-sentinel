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


def test_report_with_another_sim_is_rejected(client):
    # TRK-001 is registered to +61400000001 on the server.
    forged = make_position(truck_id="TRK-001", device_phone="+61499999999")
    body = client.post("/positions", json=forged).json()
    assert body["status"] == "REPORT_INTEGRITY"
    assert body["new"] is True
    assert client.get("/stats").json()["reports_rejected"] == 1
    assert client.get("/trucks").json() == []  # the forged position is not shown


def test_replayed_report_is_rejected(client):
    first = make_position(timestamp="2026-11-20T03:00:00+00:00")
    second = make_position(timestamp="2026-11-20T03:01:00+00:00")
    assert client.post("/positions", json=first).json()["status"] == "ok"
    assert client.post("/positions", json=second).json()["status"] == "ok"
    replay = client.post("/positions", json=first).json()
    assert replay["status"] == "REPORT_INTEGRITY"


def test_malformed_reports_get_422_not_500(client):
    bad = [
        make_position(lat=None),  # lon without lat
        make_position(timestamp="yesterday"),
        make_position(timestamp="2026-11-20T03:00:00"),  # no timezone
        make_position(truck_id="<img src=x onerror=alert(1)>"),
        make_position(lat=123.0),
        {"truck_id": "TRK-X"},
    ]
    for report in bad:
        assert client.post("/positions", json=report).status_code == 422, report


def test_spoofing_alert_stays_until_acknowledged(client):
    far = {"network_lat": -28.2, "network_lon": 153.4, "outage_in_area": False}
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00", _mock=far))
    later = make_position(timestamp="2026-11-20T03:01:00+00:00")
    assert client.post("/positions", json=later).json()["status"] == "GPS_SPOOFING"
    assert client.post("/trucks/TRK-TEST/ack").status_code == 200
    again = make_position(timestamp="2026-11-20T03:02:00+00:00")
    assert client.post("/positions", json=again).json()["status"] == "ok"


def test_ack_unknown_truck_is_404(client):
    assert client.post("/trucks/NOPE/ack").status_code == 404


def test_mock_block_is_ignored_outside_mock_mode(client, monkeypatch):
    from datetime import UTC, datetime

    from app import main, telstra_client

    seen = {}

    def fake_evaluate(pos, *args):
        seen.update(pos)
        return None

    monkeypatch.setattr(telstra_client, "MODE", "sandbox")
    monkeypatch.setattr(main.rules, "evaluate", fake_evaluate)
    report = make_position(timestamp=datetime.now(UTC).isoformat())
    assert client.post("/positions", json=report).status_code == 200
    assert seen["_mock"] is None


def test_signed_reports(client, monkeypatch):
    from app import fleet
    from simulate import sign

    monkeypatch.setattr(fleet, "SIGNING_SECRET", "test-secret")
    good = sign(make_position(timestamp="2026-11-20T03:00:00+00:00", seq=1), "test-secret")
    assert client.post("/positions", json=good).json()["status"] == "ok"

    unsigned = make_position(timestamp="2026-11-20T03:01:00+00:00", seq=2)
    assert client.post("/positions", json=unsigned).json()["status"] == "REPORT_INTEGRITY"

    tampered = sign(make_position(timestamp="2026-11-20T03:02:00+00:00", seq=3), "test-secret")
    tampered["lat"] = -28.5
    assert client.post("/positions", json=tampered).json()["status"] == "REPORT_INTEGRITY"

    other_key = sign(make_position(timestamp="2026-11-20T03:03:00+00:00", seq=4), "wrong-secret")
    assert client.post("/positions", json=other_key).json()["status"] == "REPORT_INTEGRITY"


def test_clock_runs_the_watchdog(client):
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00"))
    assert client.post("/clock", json={"now": "2026-11-20T03:02:00+00:00"}).json()["alerts"] == []
    new = client.post("/clock", json={"now": "2026-11-20T03:04:00+00:00"}).json()["alerts"]
    assert [a["type"] for a in new] == ["JAMMING_SUSPECTED"]
    truck = client.get("/trucks").json()[0]
    assert truck["status"] == "JAMMING_SUSPECTED"
    assert truck["connected"] is False
    assert client.get("/stats").json()["signal_losses"] == 1
    # Still silent a minute later: same incident, no new alert.
    assert client.post("/clock", json={"now": "2026-11-20T03:05:00+00:00"}).json()["alerts"] == []
    back = make_position(timestamp="2026-11-20T03:06:00+00:00")
    assert client.post("/positions", json=back).json()["status"] == "ok"


def test_clock_is_mock_mode_only(client, monkeypatch):
    from app import telstra_client

    monkeypatch.setattr(telstra_client, "MODE", "sandbox")
    assert client.post("/clock", json={"now": "2026-11-20T03:00:00+00:00"}).status_code == 404


def test_trucks_carry_their_network_trail(client):
    for minute in range(3):
        report = make_position(
            timestamp=f"2026-11-20T03:0{minute}:00+00:00",
            lat=-28.0 - 0.01 * minute,
            _mock={"network_lat": -28.0 - 0.01 * minute, "network_lon": 153.4},
        )
        client.post("/positions", json=report)
    trail = client.get("/trucks").json()[0]["network_trail"]
    assert trail[0] == [-28.0, 153.4]


def _event(kind="reachability-disconnected", phone="+61400000099", when="2026-11-20T03:05:00Z"):
    import json
    from pathlib import Path

    event = json.loads(
        (Path(__file__).parent / "fixtures" / "telstra" / "event_disconnected.json").read_text()
    )
    event["type"] = event["type"].rsplit(".", 1)[0] + "." + kind
    event["data"]["device"]["phoneNumber"] = phone
    event["time"] = when
    event["id"] = f"{kind}-{phone}-{when}"
    return event


def test_loss_of_connectivity_webhook(client):
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00"))
    body = client.post("/events/connectivity", json=_event()).json()
    assert body["status"] == "JAMMING_SUSPECTED"
    assert body["new"] is True
    assert client.post("/events/connectivity", json=_event()).json()["status"] == "duplicate"
    stats = client.get("/stats").json()
    assert stats["signal_losses"] == 1
    assert stats["alerts_raised"] == 1


def test_webhook_ignores_unknown_devices_and_other_events(client):
    assert client.post("/events/connectivity", json=_event()).json()["status"] == "ignored"
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00"))
    assert client.post("/events/connectivity", json=_event("reachability-data")).json() == {
        "status": "noted"
    }
    other = _event("roaming-on")
    assert client.post("/events/connectivity", json=other).json()["status"] == "ignored"


def test_webhook_checks_the_bearer_token(client, monkeypatch):
    from dataclasses import replace

    from app import main

    monkeypatch.setattr(main, "settings", replace(main.settings, loc_webhook_token="s3cret"))
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00"))
    assert client.post("/events/connectivity", json=_event()).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert client.post("/events/connectivity", json=_event(), headers=wrong).status_code == 401
    right = {"Authorization": "Bearer s3cret"}
    assert client.post("/events/connectivity", json=_event(), headers=right).status_code == 200


def test_webhook_refuses_events_without_a_token_outside_mock_mode(client, monkeypatch):
    from app import telstra_client

    monkeypatch.setattr(telstra_client, "MODE", "sandbox")
    assert client.post("/events/connectivity", json=_event()).status_code == 503


def test_demo_is_the_same_with_loss_of_connectivity_events(client):
    from simulate import run

    events = run(client, TRUCKS, datetime(2026, 11, 20, tzinfo=UTC), loc_events=True)
    by_truck = {tid: {a["type"] for _, a, _ in evs} for tid, evs in events.items()}
    assert by_truck["TRK-001"] == set()
    assert "GPS_SPOOFING" in by_truck["TRK-002"]
    assert by_truck["TRK-003"] == {"JAMMING_SUSPECTED"}
    assert by_truck["TRK-004"] == {"KNOWN_OUTAGE"}
    stats = client.get("/stats").json()
    assert (stats["alerts_raised"], stats["false_alarms_avoided"], stats["signal_losses"]) == (
        3,
        1,
        2,
    )


def _spoofing_for(client, minutes, start=0):
    """TRK-TEST keeps reporting a position 22 km off what the network sees."""
    far = {"network_lat": -28.2, "network_lon": 153.4, "outage_in_area": False}
    bodies = []
    for minute in range(start, start + minutes):
        report = make_position(timestamp=f"2026-11-20T03:{minute:02d}:00+00:00", _mock=far)
        bodies.append(client.post("/positions", json=report).json())
    return bodies


def test_high_alert_notifies_and_escalates_without_ack(client):
    bodies = _spoofing_for(client, 1)
    assert bodies[0]["alert"]["actions"]  # the playbook comes with the alert
    assert client.get("/stats").json()["notifications"] == 1
    _spoofing_for(client, 5, start=1)  # same incident, minutes 1 to 5
    notes = client.get("/notifications").json()
    assert [n["channel"] for n in notes] == ["escalation", "dispatch"]
    assert client.get("/stats").json()["escalations"] == 1


def test_ack_stops_the_escalation_and_marks_the_alert(client):
    _spoofing_for(client, 1)
    assert client.post("/trucks/TRK-TEST/ack").status_code == 200
    spoofing = [a for a in client.get("/alerts").json() if a["type"] == "GPS_SPOOFING"]
    assert spoofing[0]["acknowledged_at"] is not None
    client.post("/clock", json={"now": "2026-11-20T03:02:00+00:00"})
    assert client.get("/stats").json()["escalations"] == 0


def test_new_alert_for_the_same_truck_keeps_the_escalation_clock(client):
    _spoofing_for(client, 1)  # GPS_SPOOFING at 03:00, never acknowledged
    # The truck then goes quiet: the watchdog adds a jamming alert at 03:04,
    # and the escalation still fires 5 min after the first alert.
    client.post("/clock", json={"now": "2026-11-20T03:04:00+00:00"})
    client.post("/clock", json={"now": "2026-11-20T03:05:00+00:00"})
    assert client.get("/stats").json()["escalations"] == 1


def test_jamming_that_resolves_itself_is_not_escalated(client):
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00"))
    silent = make_position(
        timestamp="2026-11-20T03:01:00+00:00", connected=False, lat=None, lon=None
    )
    assert client.post("/positions", json=silent).json()["status"] == "JAMMING_SUSPECTED"
    back = make_position(timestamp="2026-11-20T03:03:00+00:00")
    assert client.post("/positions", json=back).json()["status"] == "ok"
    client.post("/clock", json={"now": "2026-11-20T03:10:00+00:00"})
    assert client.get("/stats").json()["escalations"] == 0


def test_alerts_get_an_investigation(client):
    far = {"network_lat": -28.2, "network_lon": 153.4, "outage_in_area": False}
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00", _mock=far))
    alert = client.get("/alerts").json()[0]
    assert alert["investigation"]["status"] == "done"
    assert alert["investigation"]["engine"] == "playbook"  # no API key in tests
    assert alert["investigation"]["verdict"] == "escalate"
    incident = client.get(f"/incidents/{alert['id']}").json()
    assert incident["steps"][0]["tool"] == "get_truck_context"
    assert client.get("/stats").json()["investigations"] == 1
    assert client.get("/incidents/999").status_code == 404


def test_investigator_can_be_turned_off(client, monkeypatch):
    from dataclasses import replace

    from app import main

    monkeypatch.setattr(main, "settings", replace(main.settings, investigator_engine="off"))
    far = {"network_lat": -28.2, "network_lon": 153.4, "outage_in_area": False}
    client.post("/positions", json=make_position(timestamp="2026-11-20T03:00:00+00:00", _mock=far))
    assert "investigation" not in client.get("/alerts").json()[0]
