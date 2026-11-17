"""Unit tests for the three detection rules."""

from app import rules
from conftest import make_position


def test_gps_matches_network_raises_nothing():
    assert rules.evaluate(make_position()) is None


def test_gps_far_from_network_is_spoofing():
    pos = make_position(_mock={"network_lat": -28.2, "network_lon": 153.4, "outage_in_area": False})
    alert = rules.evaluate(pos)
    assert alert["type"] == "GPS_SPOOFING"
    assert alert["severity"] == "high"
    assert alert["network_position"]["lat"] == -28.2
    assert "Location Verification" in alert["apis_used"]


def test_gps_slightly_off_is_uncertain_not_spoofing():
    # ~4 km gap: inside the PARTIAL band
    pos = make_position(
        _mock={"network_lat": -28.036, "network_lon": 153.4, "outage_in_area": False}
    )
    alert = rules.evaluate(pos)
    assert alert["type"] == "LOCATION_UNCERTAIN"
    assert alert["severity"] == "medium"


def test_signal_lost_without_outage_is_jamming():
    pos = make_position(connected=False, lat=None, lon=None)
    alert = rules.evaluate(pos)
    assert alert["type"] == "JAMMING_SUSPECTED"
    assert alert["severity"] == "high"
    assert "Network Availability" in alert["apis_used"]


def test_signal_lost_during_known_outage_is_not_an_incident():
    pos = make_position(
        connected=False,
        lat=None,
        lon=None,
        _mock={"network_lat": -28.0, "network_lon": 153.4, "outage_in_area": True},
    )
    alert = rules.evaluate(pos)
    assert alert["type"] == "KNOWN_OUTAGE"
    assert alert["severity"] == "info"


def test_repeat_incidents_raise_the_risk_score():
    pos = make_position(connected=False, lat=None, lon=None)
    first = rules.evaluate(pos, repeat_count=0)
    third = rules.evaluate(pos, repeat_count=2)
    assert third["risk_score"] > first["risk_score"]
    assert third["risk_score"] <= 100
