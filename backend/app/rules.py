"""Detection engine: Signal -> Insight -> Decision.

Each incoming position goes through `evaluate()`, which calls the Telstra
APIs it needs and returns either None (all good) or an alert dict that
matches contracts/alert.schema.json.
"""

from __future__ import annotations

from . import agent
from . import telstra_client as telstra

VERIFY_RADIUS_M = 2000


def evaluate(pos: dict, repeat_count: int = 0) -> dict | None:
    phone = pos["device_phone"]
    mock = pos.get("_mock")

    # Signal 1: the tracker went dark (Loss of Connectivity)
    if not pos["connected"]:
        apis = ["Loss of Connectivity", "Network Availability"]
        if telstra.outage_in_area(pos.get("postcode"), mock):
            # Known outage: explain it, but don't wake anyone up.
            return _alert(pos, "KNOWN_OUTAGE", "info", apis, repeat_count)

        net = telstra.retrieve_location(phone, mock)
        apis.append("Location Retrieval")
        return _alert(pos, "JAMMING_SUSPECTED", "high", apis, repeat_count, network=net)

    # Signal 2: the tracker is online, but is its GPS telling the truth?
    result = telstra.verify_location(phone, pos["lat"], pos["lon"], VERIFY_RADIUS_M, mock)
    apis = ["Location Verification"]

    if result == "TRUE" or result == "UNKNOWN":
        return None

    net = telstra.retrieve_location(phone, mock)
    apis.append("Location Retrieval")
    if result == "FALSE":
        return _alert(pos, "GPS_SPOOFING", "high", apis, repeat_count, network=net)
    return _alert(pos, "LOCATION_UNCERTAIN", "medium", apis, repeat_count, network=net)


def _alert(pos, alert_type, severity, apis, repeat_count, network=None) -> dict:
    gap_km = None
    if network and pos.get("lat") is not None:
        gap_km = telstra.haversine_m(pos["lat"], pos["lon"], network.lat, network.lon) / 1000

    return {
        "truck_id": pos["truck_id"],
        "timestamp": pos["timestamp"],
        "type": alert_type,
        "severity": severity,
        "risk_score": agent.score(alert_type, repeat_count),
        "explanation": agent.explain(alert_type, pos["truck_id"], gap_km),
        "reported_position": {"lat": pos["lat"], "lon": pos["lon"]}
        if pos.get("lat") is not None
        else None,
        "network_position": (
            {"lat": network.lat, "lon": network.lon, "radius_m": network.radius_m}
            if network
            else None
        ),
        "apis_used": apis,
    }
