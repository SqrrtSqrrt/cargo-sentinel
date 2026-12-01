"""Unit tests for the three detection rules."""

from datetime import UTC, datetime, timedelta

import pytest

from app import rules, telstra_client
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


# --- Hardened engine -----------------------------------------------------------

T0 = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
KM_LAT = 1 / 111.2  # degrees of latitude per km


def at(minute, **overrides):
    """A report `minute` minutes after T0."""
    when = T0 + timedelta(minutes=minute)
    return make_position(**{"timestamp": when.isoformat(), "seq": minute, **overrides})


def net(km_south=0.0, radius_m=1500, **extra):
    """Network sees the truck `km_south` km south of the default GPS position."""
    lat = -28.0 - km_south * KM_LAT
    return {"network_lat": lat, "network_lon": 153.4, "network_radius_m": radius_m, **extra}


def run(reports, state=None):
    state = state or rules.TruckState()
    return [rules.evaluate(r, 0, state) for r in reports], state


def kinds(results):
    return [a["type"] if a else None for a in results]


def test_unknown_network_answer_is_no_longer_ok():
    # The network can't locate the SIM, yet reports keep coming.
    reports = [at(i, _mock=net(unable_to_locate=True)) for i in range(4)]
    results, _ = run(reports)
    assert kinds(results) == [None, None, "LOCATION_UNVERIFIABLE", "LOCATION_UNVERIFIABLE"]


def test_rural_radius_tolerates_a_wider_gap():
    # 9 km off with a 10 km network radius is normal in the bush...
    assert rules.evaluate(at(0, _mock=net(9, radius_m=10_000))) is None


def test_city_radius_does_not():
    # ...but 9 km off with a 1 km radius is decisive.
    alert = rules.evaluate(at(0, _mock=net(9, radius_m=1000)))
    assert alert["type"] == "GPS_SPOOFING"


def test_small_city_radius_is_not_hidden_by_the_minimum_circle():
    # Location Verification is asked about >= 2 km, which would answer TRUE for a
    # 1.5 km gap. With a 300 m network radius the engine must still see the gap.
    results, _ = run([at(0, _mock=net(0, radius_m=300)), at(1, _mock=net(1.5, radius_m=300))])
    assert kinds(results) == [None, "GPS_SPOOFING"]


def test_stale_network_fix_proves_nothing():
    old = (T0 - timedelta(minutes=10)).isoformat()
    results, _ = run([at(i, _mock=net(location_time=old)) for i in range(3)])
    assert kinds(results) == [None, None, "LOCATION_UNVERIFIABLE"]


def test_network_fix_is_compared_with_the_gps_at_the_time_of_the_fix():
    # Truck driving south 1.5 km a minute. The last fix is 2 min old: it must be
    # compared with where the GPS was 2 min ago, not with where it is now.
    def south(i):
        return -28.0 - 1.5 * i * KM_LAT

    city = {"network_lon": 153.4, "network_radius_m": 300}
    reports = [at(i, lat=south(i), _mock={**city, "network_lat": south(i)}) for i in range(3)]
    old_fix = {
        **city,
        "network_lat": south(1),
        "location_time": (T0 + timedelta(minutes=1)).isoformat(),
    }
    reports.append(at(3, lat=south(3), _mock=old_fix))
    results, state = run(reports)
    assert kinds(results) == [None, None, None, None]
    assert state.score == 0


def test_gps_teleport_is_caught_without_the_network():
    no_network = {"outage_in_area": False}
    results, _ = run([at(0, _mock=no_network), at(1, lat=-28.0 - 60 * KM_LAT, _mock=no_network)])
    assert kinds(results) == [None, "GPS_SPOOFING"]
    assert results[1]["evidence"][0]["kind"] == "TELEPORT"


def test_frozen_gps_while_the_network_moves():
    # TRK-002's pattern: GPS stuck, network moving 1.5 km a minute.
    results, _ = run([at(i, _mock=net(1.5 * i)) for i in range(4)])
    assert kinds(results) == [None, None, "LOCATION_UNCERTAIN", "GPS_SPOOFING"]
    assert {e["kind"] for e in results[3]["evidence"]} >= {"NETWORK_MISMATCH", "FROZEN_GPS"}


def test_one_outlier_never_raises_a_high_alert_and_fades():
    reports = [at(0, _mock=net()), at(1, _mock=net(4))]  # one 4 km outlier
    reports += [at(i, _mock=net()) for i in range(2, 9)]
    results, state = run(reports)
    assert kinds(results)[:2] == [None, "LOCATION_UNCERTAIN"]
    assert "GPS_SPOOFING" not in kinds(results)
    assert results[-1] is None  # back to normal after 5 consistent reports
    assert state.level == "NORMAL"


def test_watch_does_not_flap_back_on_the_first_good_reading():
    results, _ = run([at(0, _mock=net(4)), at(1, _mock=net())])
    assert kinds(results) == ["LOCATION_UNCERTAIN", "LOCATION_UNCERTAIN"]


def test_the_same_network_fix_counts_once():
    # Truck parked in one cell with a biased fix: same evidence every minute.
    results, state = run([at(i, _mock=net(4)) for i in range(6)])
    assert set(kinds(results)) == {"LOCATION_UNCERTAIN"}
    assert state.score == 3


def test_verification_and_retrieval_are_not_counted_twice():
    alert = rules.evaluate(at(0, _mock=net(4)))
    network_items = [e for e in alert["evidence"] if e["kind"].startswith("NETWORK")]
    assert len(network_items) == 1
    assert alert["apis_used"] == ["Location Verification", "Location Retrieval"]


def test_verification_true_saves_the_retrieval_call():
    results, state = run([at(0, _mock=net()), at(1, _mock=net())])
    assert state.score == 0
    assert state.reports_since_retrieval == 1  # second report used the shortcut


def test_alert_stays_until_acknowledged():
    state = rules.TruckState()
    assert rules.evaluate(at(0, _mock=net(22)), 0, state)["type"] == "GPS_SPOOFING"
    assert rules.evaluate(at(1, _mock=net()), 0, state)["type"] == "GPS_SPOOFING"
    rules.acknowledge(state)
    assert rules.evaluate(at(2, _mock=net()), 0, state) is None


def test_no_gps_fix_is_watched_and_followed_on_the_network():
    reports = [at(i, lat=None, lon=None, fix=False, _mock=net(1.5 * i)) for i in range(5)]
    results, _ = run(reports)
    assert kinds(results) == [
        None,
        None,
        "LOCATION_UNCERTAIN",
        "LOCATION_UNCERTAIN",
        "LOCATION_UNCERTAIN",
    ]
    assert results[-1]["network_position"]["lat"] == pytest.approx(-28.0 - 6 * KM_LAT)


def test_known_outage_has_a_deadline():
    end = (T0 + timedelta(minutes=10)).isoformat()
    mock = {**net(), "outage_in_area": True, "outage_end": end}
    reports = [at(0, _mock=net())]
    reports += [at(i, connected=False, lat=None, lon=None, _mock=mock) for i in (1, 25, 26)]
    results, _ = run(reports)
    assert kinds(results) == [None, "KNOWN_OUTAGE", "KNOWN_OUTAGE", "JAMMING_SUSPECTED"]


def test_outage_that_starts_after_the_silence_is_no_excuse():
    late = (T0 + timedelta(minutes=20)).isoformat()
    mock = {**net(), "outage_in_area": True, "outage_start": late}
    results, _ = run([at(0, _mock=net()), at(1, connected=False, lat=None, lon=None, _mock=mock)])
    assert kinds(results) == [None, "JAMMING_SUSPECTED"]


def test_outage_cleared_gives_15_minutes_to_reconnect():
    in_outage = {**net(), "outage_in_area": True}
    reports = [at(0, _mock=net()), at(1, connected=False, lat=None, lon=None, _mock=in_outage)]
    reports += [at(i, connected=False, lat=None, lon=None, _mock=net()) for i in (2, 17, 18)]
    results, _ = run(reports)
    assert kinds(results) == [
        None,
        "KNOWN_OUTAGE",
        "KNOWN_OUTAGE",
        "KNOWN_OUTAGE",
        "JAMMING_SUSPECTED",
    ]


def test_coverage_gap_buys_time_then_expires():
    # Last confirmed position at the demo gap (see app/coverage.py).
    gap = {"lat": -31.10027, "lon": 152.84971}
    here = {"network_lat": gap["lat"], "network_lon": gap["lon"], "network_radius_m": 10_000}
    silent = {"connected": False, "lat": None, "lon": None, "_mock": here}
    reports = [at(0, **gap, _mock=here)] + [at(i, **silent) for i in (1, 19, 20)]
    results, _ = run(reports)
    assert kinds(results) == [None, "COVERAGE_GAP", "COVERAGE_GAP", "JAMMING_SUSPECTED"]
    assert results[1]["severity"] == "info"


def test_api_errors_degrade_to_unverifiable(monkeypatch):
    down = telstra_client.NetworkUnavailable("TIMEOUT")
    monkeypatch.setattr(telstra_client, "verify_location", lambda *a, **k: down)
    monkeypatch.setattr(telstra_client, "retrieve_location", lambda *a, **k: down)
    results, state = run([at(i) for i in range(3)])
    assert kinds(results) == [None, None, "LOCATION_UNVERIFIABLE"]
    assert state.api_errors == 2


def test_integrity_checks():
    state = rules.TruckState()
    rules.evaluate(at(5), 0, state)
    expected = "+61400000099"
    assert rules.check_integrity(at(6), state, expected) is None
    wrong_sim = rules.check_integrity(at(6, device_phone="+61499999999"), state, expected)
    assert wrong_sim["type"] == "REPORT_INTEGRITY"
    assert wrong_sim["severity"] == "high"
    assert "WRONG_SIM" in {e["kind"] for e in wrong_sim["evidence"]}
    assert rules.check_integrity(at(4), state, expected)["evidence"][0]["kind"] == "REPLAY"
    reused_seq = at(6, seq=5)
    assert rules.check_integrity(reused_seq, state, expected)["evidence"][0]["kind"] == "REPLAY"
    far_future = at(6)
    assert rules.check_integrity(far_future, state, expected, now=T0) is not None


# --- Watchdog, reconnection, fleet consensus -------------------------------------

GAP = {"lat": -31.10027, "lon": 152.84971}
AT_GAP = {"network_lat": GAP["lat"], "network_lon": GAP["lon"], "network_radius_m": 10_000}


def at_minute(minute):
    return T0 + timedelta(minutes=minute)


def test_watchdog_flags_a_tracker_that_stops_reporting():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=net()), 0, state)
    phone = "+61400000099"
    assert rules.evaluate_missing("TRK-TEST", phone, at_minute(3), 0, state) is None
    alert = rules.evaluate_missing("TRK-TEST", phone, at_minute(4), 0, state)
    assert alert["type"] == "JAMMING_SUSPECTED"
    assert alert["evidence"][0]["kind"] == "NO_REPORTS"
    assert "Loss of Connectivity" not in alert["apis_used"]
    # A late report from the tracker is still accepted, and ends the silence.
    assert state.last_ts == T0
    assert rules.check_integrity(at(5, _mock=net()), state, phone) is None
    assert rules.evaluate(at(5, _mock=net()), 0, state) is None
    assert state.silence is None


def test_watchdog_rechecks_at_most_once_a_minute():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=net()), 0, state)
    first = rules.evaluate_missing("TRK-TEST", "+61400000099", at_minute(4), 0, state)
    again = rules.evaluate_missing("TRK-TEST", "+61400000099", at_minute(4.5), 0, state)
    assert first is not None
    assert again is None


def test_watchdog_respects_a_known_coverage_gap():
    state = rules.TruckState()
    rules.evaluate(at(0, **GAP, _mock=AT_GAP), 0, state)
    alert = rules.evaluate_missing("TRK-TEST", "+61400000099", at_minute(4), 0, state)
    assert alert["type"] == "COVERAGE_GAP"
    late = rules.evaluate_missing("TRK-TEST", "+61400000099", at_minute(19), 0, state)
    assert late["type"] == "JAMMING_SUSPECTED"


def test_reconnection_must_be_reachable():
    no_network = {"outage_in_area": False}
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=no_network), 0, state)
    rules.evaluate(at(1, connected=False, lat=None, lon=None, _mock=no_network), 0, state)
    # 12 km in 5 min is 144 km/h: too fast for a truck limited to 100 km/h.
    rules.evaluate(at(5, lat=-28.0 - 12 * KM_LAT, _mock=no_network), 0, state)
    assert "UNREACHABLE_AFTER_SILENCE" in {e["kind"] for e in state.recent_positive}


def test_normal_reconnection_is_fine():
    no_network = {"outage_in_area": False}
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=no_network), 0, state)
    rules.evaluate(at(1, connected=False, lat=None, lon=None, _mock=no_network), 0, state)
    rules.evaluate(at(10, lat=-28.0 - 15 * KM_LAT, _mock=no_network), 0, state)  # 90 km/h
    assert not state.recent_positive


def test_gap_with_signal_for_another_truck_gives_no_grace():
    fleet = rules.FleetView()
    other = make_position(truck_id="TRK-OTHER", timestamp=at_minute(-10).isoformat())
    rules.evaluate({**other, **GAP, "_mock": AT_GAP}, 0, rules.TruckState(), fleet)
    state = rules.TruckState()
    rules.evaluate(at(0, **GAP, _mock=AT_GAP), 0, state, fleet)
    alert = rules.evaluate(
        at(1, connected=False, lat=None, lon=None, _mock=AT_GAP), 0, state, fleet
    )
    assert alert["type"] == "JAMMING_SUSPECTED"
    assert "GAP_HAS_SIGNAL" in {e["kind"] for e in alert["evidence"]}


def _go_silent(fleet, truck_id, minute, lat=-29.0):
    here = {"network_lat": lat, "network_lon": 153.0, "network_radius_m": 3000}
    state = rules.TruckState()
    pos = {"truck_id": truck_id, "lat": lat, "lon": 153.0, "_mock": here}
    rules.evaluate(at(minute, **pos), 0, state, fleet)
    silent = {**pos, "connected": False, "lat": None, "lon": None}
    return state, rules.evaluate(at(minute + 1, **silent), 0, state, fleet)


def test_unmapped_dead_zone_learned_from_the_fleet():
    fleet = rules.FleetView()
    _, first = _go_silent(fleet, "TRK-A", 0)
    _, second = _go_silent(fleet, "TRK-B", 2)
    state, third = _go_silent(fleet, "TRK-C", 4)
    # The first two trucks pay for it: the zone is only learned at the third.
    assert [first["type"], second["type"], third["type"]] == [
        "JAMMING_SUSPECTED",
        "JAMMING_SUSPECTED",
        "COVERAGE_GAP",
    ]
    silent = {"truck_id": "TRK-C", "connected": False, "lat": None, "lon": None}
    late = rules.evaluate(at(27, **silent, _mock=net()), 0, state, fleet)
    assert late["type"] == "JAMMING_SUSPECTED"


def test_silence_far_from_the_others_is_not_excused():
    fleet = rules.FleetView()
    _go_silent(fleet, "TRK-A", 0)
    _go_silent(fleet, "TRK-B", 2)
    _, far = _go_silent(fleet, "TRK-C", 4, lat=-30.0)  # 110 km away
    assert far["type"] == "JAMMING_SUSPECTED"


def test_jamming_verdict_sticks_for_the_rest_of_the_silence():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=net()), 0, state)
    first = rules.evaluate(at(1, connected=False, lat=None, lon=None, _mock=net()), 0, state)
    in_outage = {**net(), "outage_in_area": True}
    later = rules.evaluate(at(2, connected=False, lat=None, lon=None, _mock=in_outage), 0, state)
    assert first["type"] == later["type"] == "JAMMING_SUSPECTED"


def test_bad_signature_is_an_integrity_failure():
    alert = rules.check_integrity(at(0), rules.TruckState(), None, signature_ok=False)
    assert alert["evidence"][0]["kind"] == "BAD_SIGNATURE"
    assert rules.check_integrity(at(0), rules.TruckState(), None, signature_ok=None) is None


# --- Loss of Connectivity events and device checks ----------------------------------

IMEI = "356938035643809"


def with_device(km_south=0.0, imei=IMEI, **extra):
    return net(km_south, imei=imei, **extra)


def test_loss_of_connectivity_event_starts_a_silence():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=net()), 0, state)
    alert = rules.evaluate_disconnect("TRK-TEST", "+61400000099", at_minute(1), 0, state)
    assert alert["type"] == "JAMMING_SUSPECTED"
    assert alert["evidence"][0]["kind"] == "LOSS_OF_CONNECTIVITY"
    assert "Loss of Connectivity" in alert["apis_used"]
    assert state.last_ts == T0  # a report sent just before the event is still accepted


def test_watchdog_notes_a_reachable_sim_that_sends_nothing():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=net()), 0, state)
    rules.note_reachable(state)
    alert = rules.evaluate_missing("TRK-TEST", "+61400000099", at_minute(4), 0, state)
    assert "reachable" in alert["evidence"][0]["summary"]


def test_sim_moved_to_another_device_is_caught_on_reconnection():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=with_device()), 0, state)
    rules.evaluate(at(1, connected=False, lat=None, lon=None, _mock=with_device()), 0, state)
    alert = rules.evaluate(at(4, _mock=with_device(imei="351111111111111")), 0, state)
    assert alert["type"] == "DEVICE_TAMPERING"
    assert alert["evidence"][0]["kind"] == "IMEI_CHANGED"
    assert "Control Center" in alert["apis_used"]


def test_deactivated_sim_is_caught_when_the_silence_starts():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=with_device()), 0, state)
    off = with_device(sim_status="DEACTIVATED")
    alert = rules.evaluate(at(1, connected=False, lat=None, lon=None, _mock=off), 0, state)
    assert alert["type"] == "DEVICE_TAMPERING"
    assert alert["evidence"][0]["kind"] == "SIM_NOT_ACTIVE"


def test_device_is_checked_every_30_minutes_while_all_is_well():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=with_device()), 0, state)
    swapped = with_device(imei="351111111111111")
    assert rules.evaluate(at(10, _mock=swapped), 0, state) is None  # not due yet
    assert rules.evaluate(at(30, _mock=swapped), 0, state)["type"] == "DEVICE_TAMPERING"


def test_acknowledged_device_change_binds_the_new_device():
    state = rules.TruckState()
    rules.evaluate(at(0, _mock=with_device()), 0, state)
    new = with_device(imei="351111111111111")
    assert rules.evaluate(at(30, _mock=new), 0, state)["type"] == "DEVICE_TAMPERING"
    rules.acknowledge(state)  # the operator confirms the tracker was replaced
    assert rules.evaluate(at(60, _mock=new), 0, state) is None
    assert state.expected_imei == "351111111111111"


def test_no_control_center_data_means_no_device_check():
    state = rules.TruckState()
    assert rules.evaluate(at(0, _mock=net()), 0, state) is None
    assert state.last_device_check is None


def test_outage_must_match_the_tracker_technology_and_place():
    here = (-28.05, 153.05)
    square = telstra_client.parse_wkt_area(
        "POLYGON ((153.0 -28.0, 153.1 -28.0, 153.1 -28.1, 153.0 -28.1, 153.0 -28.0))"
    )
    elsewhere = telstra_client.parse_wkt_area(
        "POLYGON ((150.0 -33.0, 150.1 -33.0, 150.1 -33.1, 150.0 -33.1, 150.0 -33.0))"
    )
    outage = telstra_client.Outage
    assert rules._outage_affects_tracker(outage(technology="4G", area=square), here)
    assert not rules._outage_affects_tracker(outage(technology="5G"), here)
    assert not rules._outage_affects_tracker(outage(technology="4G", area=elsewhere), here)
    assert rules._outage_affects_tracker(outage(), None)  # nothing to check against


def test_only_healthy_trucks_count_as_dead_zone_evidence():
    fleet = rules.FleetView()
    # Two trucks that were already in trouble go silent at the same spot...
    state_a, _ = _go_silent(fleet, "TRK-A", 0)
    rejected = rules.TruckState(last_rejected=at_minute(1))
    here = {"network_lat": -29.0, "network_lon": 153.0, "network_radius_m": 3000}
    pos_b = {"truck_id": "TRK-B", "lat": -29.0, "lon": 153.0, "_mock": here}
    rules.evaluate(at(2, **pos_b), 0, rejected, fleet)
    silent_b = {**pos_b, "connected": False, "lat": None, "lon": None}
    rules.evaluate(at(3, **silent_b), 0, rejected, fleet)
    alerted = rules.TruckState(level="ALERT")
    pos_c = {**pos_b, "truck_id": "TRK-C"}
    rules.evaluate(at(3, **pos_c), 0, alerted, fleet)
    rules.evaluate(at(4, **{**silent_b, "truck_id": "TRK-C"}), 0, alerted, fleet)
    # ...so a third silence there is still treated as jamming: only TRK-A counts.
    _, third = _go_silent(fleet, "TRK-D", 5)
    assert third["type"] == "JAMMING_SUSPECTED"
