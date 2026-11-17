"""Fake truck fleet driving Brisbane -> Sydney on the Pacific Highway.

Each tick is one minute of driving. Every truck posts a position report to
the backend (see contracts/position.schema.json). Some trucks run a scripted
incident so the demo shows each detection rule:

    TRK-001  normal trip, never alerts
    TRK-002  GPS spoofing from tick 15: the tracker keeps reporting the spot
             where it was, while the network sees the truck moving away
    TRK-003  jamming from tick 25 to 34: signal lost, no outage in the area
    TRK-004  known outage from tick 12 to 20: signal lost inside a Telstra
             outage, should NOT raise an alert

Usage:
    python simulate.py                 # 60 ticks, 1 second apart
    python simulate.py --ticks 120 --interval 0.3
    python simulate.py --backend http://localhost:8000
"""

from __future__ import annotations

import argparse
import math
import time
from datetime import UTC, datetime, timedelta

import httpx

# (lat, lon, postcode) along the Pacific Highway
ROUTE = [
    (-27.4698, 153.0251, "4000"),  # Brisbane
    (-28.0167, 153.4000, "4217"),  # Gold Coast
    (-28.8667, 153.5667, "2478"),  # Ballina
    (-29.6904, 152.9330, "2460"),  # Grafton
    (-30.2963, 153.1135, "2450"),  # Coffs Harbour
    (-31.4333, 152.9000, "2444"),  # Port Macquarie
    (-32.9283, 151.7817, "2300"),  # Newcastle
    (-33.8688, 151.2093, "2000"),  # Sydney
]

KM_PER_TICK = 1.5  # ~90 km/h, one tick = one minute

TRUCKS = [
    {"id": "TRK-001", "phone": "+61400000001", "start_km": 0, "scenario": None},
    {"id": "TRK-002", "phone": "+61400000002", "start_km": 60, "scenario": ("spoof", 15, None)},
    {"id": "TRK-003", "phone": "+61400000003", "start_km": 150, "scenario": ("jam", 25, 34)},
    {"id": "TRK-004", "phone": "+61400000004", "start_km": 250, "scenario": ("outage", 12, 20)},
]


def _dist_km(a, b) -> float:
    r = 6371
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = math.radians(b[0] - a[0]), math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


SEGMENTS = [_dist_km(ROUTE[i], ROUTE[i + 1]) for i in range(len(ROUTE) - 1)]
ROUTE_KM = sum(SEGMENTS)


def point_at(km: float) -> tuple[float, float, str]:
    """Position and postcode `km` kilometres along the route."""
    km = min(max(km, 0), ROUTE_KM)
    for i, seg in enumerate(SEGMENTS):
        if km <= seg:
            t = km / seg
            a, b = ROUTE[i], ROUTE[i + 1]
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2]
        km -= seg
    last = ROUTE[-1]
    return last[0], last[1], last[2]


def build_report(truck: dict, tick: int, now: datetime, frozen: dict) -> dict:
    lat, lon, postcode = point_at(truck["start_km"] + tick * KM_PER_TICK)
    report = {
        "truck_id": truck["id"],
        "device_phone": truck["phone"],
        "timestamp": now.isoformat(),
        "connected": True,
        "lat": round(lat, 5),
        "lon": round(lon, 5),
        "postcode": postcode,
        "_mock": {"network_lat": lat, "network_lon": lon, "outage_in_area": False},
    }

    scenario = truck["scenario"]
    if not scenario:
        return report

    kind, start, end = scenario
    active = tick >= start and (end is None or tick <= end)

    if kind == "spoof" and active:
        # GPS stays stuck where the truck was when the attack began
        frozen.setdefault(truck["id"], (report["lat"], report["lon"]))
        report["lat"], report["lon"] = frozen[truck["id"]]

    elif kind == "jam" and active:
        report.update(connected=False, lat=None, lon=None)

    elif kind == "outage" and active:
        report.update(connected=False, lat=None, lon=None)
        report["_mock"]["outage_in_area"] = True

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--backend", default="http://localhost:8000")
    parser.add_argument("--ticks", type=int, default=60)
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between ticks")
    args = parser.parse_args()

    client = httpx.Client(base_url=args.backend, timeout=10)
    client.post("/reset")

    start = datetime.now(UTC)
    frozen: dict = {}
    for tick in range(args.ticks):
        now = start + timedelta(minutes=tick)
        for truck in TRUCKS:
            res = client.post("/positions", json=build_report(truck, tick, now, frozen)).json()
            if res.get("new"):
                a = res["alert"]
                print(
                    f"[tick {tick:3}] {a['severity'].upper():6} {a['type']:<20} {a['explanation']}"
                )
        time.sleep(args.interval)

    print("\nStats:", client.get("/stats").json())


if __name__ == "__main__":
    main()
