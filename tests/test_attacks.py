"""Every attack in simulate.ATTACK_TRUCKS must reach its expected outcome:
detected in time, or not detected when that is a documented limit. Honest
trucks on a noisy network must never raise a high alert."""

from datetime import UTC, datetime

import pytest

from simulate import ATTACK_TRUCKS, HONEST_FLEET, outcome, run

START = datetime(2026, 11, 20, tzinfo=UTC)


@pytest.mark.parametrize("loc_events", [False, True], ids=["reports", "loc-events"])
@pytest.mark.parametrize("truck", ATTACK_TRUCKS, ids=lambda t: t["id"])
def test_attack_scenario(client, truck, loc_events):
    # Silences are either `connected: false` reports or Loss of Connectivity events.
    events = run(client, [truck], START, loc_events=loc_events)[truck["id"]]
    ok, why = outcome(truck, [(tick, alert) for tick, alert, _ in events])
    assert ok, why


def test_honest_fleet_raises_no_high_alert(client):
    events = run(client, HONEST_FLEET, START)
    alerts = [a for evs in events.values() for _, a, _ in evs]
    highs = [(a["truck_id"], a["type"]) for a in alerts if a["severity"] == "high"]
    assert highs == []
    # Price of the noisy network model: 13 medium alerts over 200 truck-hours
    # today (dashboard only). Fail if a change makes it much worse.
    assert sum(a["severity"] == "medium" for a in alerts) <= 20


def test_attacks_still_caught_when_run_together(client):
    # What `simulate.py --set attacks` does: every attack at once, on one backend.
    # Silences from attacked trucks must not pass for a dead zone.
    events = run(client, ATTACK_TRUCKS, START)
    failures = []
    for truck in ATTACK_TRUCKS:
        ok, why = outcome(truck, [(tick, alert) for tick, alert, _ in events[truck["id"]]])
        if not ok:
            failures.append(f"{truck['id']}: {why}")
    assert failures == []
