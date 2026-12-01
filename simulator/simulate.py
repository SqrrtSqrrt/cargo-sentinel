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

Beyond the demo, ATTACK_TRUCKS runs one truck per attack in
docs/threat-model.md, each with the outcome the engine should reach, and
HONEST_FLEET runs 20 honest trucks with network noise to count false alarms.

Network profiles:

    exact  the network sees the true position, +/-1.5 km. The demo trucks use
           it, so the demo is the same on every run.
    cells  a rough cellular model: the network position is the serving cell's
           site plus a fixed error per cell, and the radius grows from ~1 km
           in cities to ~3 km near towns and ~10 km in between. Trucks also
           lose signal in a coverage gap from km 420 to 435. These numbers are
           assumptions, not Telstra data (docs/sandbox-checklist.md, V4).

Usage:
    python simulate.py                      # demo trucks, 60 ticks, 1 second apart
    python simulate.py --ticks 120 --interval 0.3
    python simulate.py --set attacks --interval 0 --report
    python simulate.py --backend http://localhost:8000
    python simulate.py --signing-secret "$REPORT_SIGNING_SECRET"   # signed reports
    python simulate.py --loc-events     # silences as Loss of Connectivity events

After each tick the simulator posts its clock to POST /clock, so the backend's
watchdog can notice trackers that stopped reporting altogether.
"""

from __future__ import annotations

import argparse
import bisect
import copy
import hashlib
import hmac
import json
import math
import random
import time
import zlib
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import httpx

# Towns along the Pacific Highway: (lat, lon, postcode). Route km (the unit every
# scenario below is written in) were first measured on straight lines between them.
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

# Suburb for each postcode, as Network Availability needs suburb + state + postcode.
SUBURBS = {
    "4000": "Brisbane",
    "4217": "Surfers Paradise",
    "2478": "Ballina",
    "2460": "Grafton",
    "2450": "Coffs Harbour",
    "2444": "Port Macquarie",
    "2300": "Newcastle",
    "2000": "Sydney",
}

KM_PER_TICK = 1.5  # ~90 km/h, one tick = one minute
DEFAULT_SEED = 7

# Loss of Connectivity event type (CAMARA Device Reachability Status, assumed: V8)
EVENT_DISCONNECTED = (
    "org.camaraproject.device-reachability-status-subscriptions.v0.reachability-disconnected"
)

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

# The trucks drive on the real road: the Brisbane -> Sydney driving route, from
# OpenStreetMap data via OSRM (scripts/build_route.py). Route km are stretched
# evenly onto it (it is ~15% longer than the straight lines), so every scenario
# keeps its place: towns, city zones, the coverage gap. A truck covering 1.5 route
# km a minute drives ~1.7 km of road, ~100 km/h.
ROAD = [
    tuple(p)
    for p in json.loads((Path(__file__).parent / "pacific_highway.json").read_text())["points"]
]
ROAD_CUM = [0.0]
for _a, _b in zip(ROAD, ROAD[1:], strict=False):
    ROAD_CUM.append(ROAD_CUM[-1] + _dist_km(_a, _b))
ROAD_KM = ROAD_CUM[-1]
ROAD_SCALE = ROAD_KM / ROUTE_KM


def _road_km_of(town: tuple[float, float, str]) -> float:
    """Road km of the point of the road closest to a town."""
    kx, ky = 111.32 * math.cos(math.radians(town[0])), 111.32
    best_d, best_km = math.inf, 0.0
    for i, (a, b) in enumerate(zip(ROAD, ROAD[1:], strict=False)):
        ax, ay = (a[1] - town[1]) * kx, (a[0] - town[0]) * ky
        dx, dy = (b[1] - a[1]) * kx, (b[0] - a[0]) * ky
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / ((dx * dx + dy * dy) or 1e-12)))
        d = math.hypot(ax + t * dx, ay + t * dy)
        if d < best_d:
            best_d, best_km = d, ROAD_CUM[i] + t * (ROAD_CUM[i + 1] - ROAD_CUM[i])
    return best_km


TOWN_ROAD_KM = [_road_km_of(town) for town in ROUTE]


def point_at(km: float) -> tuple[float, float, str]:
    """Position `km` route kilometres along the road, with the nearest town's postcode."""
    road_km = min(max(km, 0), ROUTE_KM) * ROAD_SCALE
    i = min(max(bisect.bisect_left(ROAD_CUM, road_km), 1), len(ROAD) - 1)
    a, b = ROAD[i - 1], ROAD[i]
    t = (road_km - ROAD_CUM[i - 1]) / ((ROAD_CUM[i] - ROAD_CUM[i - 1]) or 1e-9)
    town = min(range(len(ROUTE)), key=lambda j: abs(TOWN_ROAD_KM[j] - road_km))
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, ROUTE[town][2]


# --- "cells" network model ---------------------------------------------------

GAP_KM = (420.0, 435.0)
CITY_KM = ((0, 30), (55, 95), (650, 695), (750, 800))
TOWN_KM = ((159, 175), (269, 285), (339, 355), (467, 483))
# zone -> (distance between cell sites in km, network radius in m)
ZONES = {"city": (1.5, 1_000), "town": (5.0, 3_000), "rural": (18.0, 10_000)}
CELL_BIAS = 0.3  # fixed error per cell, as a share of its radius
OUTLIER_RATE = 0.005  # share of fixes that land far off (honest fleet only)
OUTLIER_MAX = 2.0  # how far, in radii


def zone_at(km: float) -> str:
    if any(a <= km < b for a, b in CITY_KM):
        return "city"
    if any(a <= km < b for a, b in TOWN_KM):
        return "town"
    return "rural"


@lru_cache(maxsize=8)
def cell_sites(seed: int = DEFAULT_SEED) -> tuple[tuple[float, float, float, float], ...]:
    """(route km, radius m, east error m, north error m) for every cell site."""
    kms = []
    km = 0.0
    while km <= ROUTE_KM:
        kms.append(km)
        km += ZONES[zone_at(km)][0]
    sites = []
    for i, km in enumerate(kms):
        left = (km - kms[i - 1]) / 2 if i else 0
        right = (kms[i + 1] - km) / 2 if i + 1 < len(kms) else 0
        rng = random.Random(zlib.crc32(f"{seed}:site:{i}".encode()))  # noqa: S311 (simulation)
        zone_radius = ZONES[zone_at(km)][1]
        bias = rng.uniform(0, CELL_BIAS * zone_radius)
        angle = rng.uniform(0, 2 * math.pi)
        # The network's radius roughly covers the area the cell serves.
        radius = max(zone_radius, 0.9 * (max(left, right) * 1000 + bias))
        sites.append((km, radius, bias * math.cos(angle), bias * math.sin(angle)))
    return tuple(sites)


@lru_cache(maxsize=8)
def _site_kms(seed: int) -> tuple[float, ...]:
    return tuple(s[0] for s in cell_sites(seed))


def _serving_cell(km: float, seed: int) -> tuple[float, float, float, float]:
    sites, kms = cell_sites(seed), _site_kms(seed)
    i = bisect.bisect_left(kms, km)
    nearby = [sites[j] for j in (i - 1, i) if 0 <= j < len(sites)]
    return min(nearby, key=lambda s: abs(s[0] - km))


def _offset(lat: float, lon: float, east_m: float, north_m: float) -> tuple[float, float]:
    return lat + north_m / 111_320, lon + east_m / (111_320 * math.cos(math.radians(lat)))


def network_view(truck: dict, km: float, tick: int, seed: int) -> tuple[float, float, float | None]:
    """Where the network places a SIM that is `km` along the route: (lat, lon, radius)."""
    if truck.get("profile", "exact") == "exact":
        lat, lon, _ = point_at(km)
        return lat, lon, None
    site_km, radius, east, north = _serving_cell(km, seed)
    if truck.get("outliers"):
        rng = random.Random(zlib.crc32(f"{seed}:{truck['id']}:{tick}".encode()))  # noqa: S311
        if rng.random() < OUTLIER_RATE:
            angle, extra = rng.uniform(0, 2 * math.pi), rng.uniform(0, OUTLIER_MAX * radius)
            east, north = east + extra * math.cos(angle), north + extra * math.sin(angle)
    lat, lon, _ = point_at(site_km)
    lat, lon = _offset(lat, lon, east, north)
    return lat, lon, radius


# --- Attack scenarios ----------------------------------------------------------
# Each has an `expect`: the alert type the engine must raise, and by which tick
# at the latest; or type None for an attack it is known not to catch (the
# limits documented in docs/threat-model.md), with the severities it must not
# raise. No truck may raise anything but info before its scenario starts.
# The by_tick values are what the engine achieves today plus a small margin.

RURAL_KM = 185  # Ballina-Grafton stretch: rural cells, no town before km 269
# Port Macquarie-Newcastle stretch, rural too. The attacks that make a tracker go
# silent each get their own spot there: run together, five trucks falling silent
# at the same place and minute would look like a dead zone to fleet consensus.
QUIET_KM = 495

ATTACK_TRUCKS = [
    {
        "id": "ATK-DRIFT-CITY",
        "phone": "+61400000101",
        "attack": "GPS drifts back 100 m a minute, in Brisbane (40 km/h)",
        "start_km": 2,
        "km_per_tick": 0.67,
        "profile": "cells",
        "ticks": 45,
        "scenario": {"kind": "drift", "start": 3, "rate_km": 0.1},
        "expect": {"type": "GPS_SPOOFING", "by_tick": 30},
    },
    {
        "id": "ATK-DRIFT-RURAL",
        "phone": "+61400000102",
        "attack": "GPS drifts back 300 m a minute, rural",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 55,
        "scenario": {"kind": "drift", "start": 3, "rate_km": 0.3},
        # Known limit: medium only. Each 18 km cell agrees with the lagging GPS
        # for part of its length, so the score never builds up to an alert.
        "expect": {"type": "LOCATION_UNCERTAIN", "by_tick": 40},
    },
    {
        "id": "ATK-DRIFT-UNDER",
        "phone": "+61400000103",
        "attack": "GPS drifts 3 km behind and stays there, rural",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 55,
        "scenario": {"kind": "drift", "start": 3, "rate_km": 0.1, "cap_km": 3},
        "expect": {"type": None, "forbid": ["high"]},
    },
    {
        "id": "ATK-ROUTE-CITY",
        "phone": "+61400000104",
        "attack": "truck stops, GPS keeps driving the route, in Brisbane",
        "start_km": 2,
        "km_per_tick": 0.67,
        "profile": "cells",
        "ticks": 40,
        "scenario": {"kind": "fake_route", "start": 5},
        "expect": {"type": "GPS_SPOOFING", "by_tick": 15},
    },
    {
        "id": "ATK-ROUTE-RURAL",
        "phone": "+61400000105",
        "attack": "truck stops, GPS keeps driving the route, rural",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 50,
        "scenario": {"kind": "fake_route", "start": 5},
        "expect": {"type": "GPS_SPOOFING", "by_tick": 35},
    },
    {
        "id": "ATK-ROUTE-NEAR",
        "phone": "+61400000106",
        "attack": "truck unloads, GPS shows a rest stop 4 km down the road, rural",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 50,
        "scenario": {"kind": "fake_route", "start": 5, "cap_km": 4},
        "expect": {"type": None, "forbid": ["high"]},
    },
    {
        "id": "ATK-TELEPORT",
        "phone": "+61400000107",
        "attack": "GPS jumps 50 km ahead",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 20,
        "scenario": {"kind": "teleport", "start": 10, "jump_km": 50},
        "expect": {"type": "GPS_SPOOFING", "by_tick": 10},
    },
    {
        "id": "ATK-GNSS-JAM",
        "phone": "+61400000108",
        "attack": "GNSS jammer: the tracker loses its GPS fix but stays online",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 30,
        "scenario": {"kind": "gnss_jam", "start": 5},
        "expect": {"type": "LOCATION_UNCERTAIN", "by_tick": 8, "forbid": ["high"]},
    },
    {
        "id": "ATK-GAP-JAM",
        "phone": "+61400000109",
        "attack": "truck stops inside the coverage gap and stays silent",
        "start_km": 400,
        "profile": "cells",
        "ticks": 60,
        "scenario": {"kind": "stop", "start": 14, "stop_km": 425},
        "expect": {"type": "JAMMING_SUSPECTED", "by_tick": 34},
    },
    {
        "id": "HON-GAP",
        "phone": "+61400000110",
        "attack": "none: honest truck crossing the coverage gap",
        "start_km": 405,
        "profile": "cells",
        "ticks": 40,
        "scenario": None,
        "expect": {"type": "COVERAGE_GAP", "by_tick": 10, "forbid": ["high", "medium"]},
    },
    {
        "id": "ATK-OUTAGE-JAM",
        "phone": "+61400000111",
        "attack": "truck stops and is jammed during a 30 min Telstra outage",
        "start_km": 300,
        "ticks": 70,
        "scenario": {"kind": "outage_jam", "start": 5, "silent_ticks": 60, "outage_ticks": 30},
        "expect": {"type": "JAMMING_SUSPECTED", "by_tick": 51},
    },
    {
        "id": "ATK-STALE",
        "phone": "+61400000112",
        "attack": "tracker switched off, fake reports sent instead (network fix goes stale)",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 30,
        "scenario": {"kind": "stale_network", "start": 5},
        "expect": {"type": "LOCATION_UNVERIFIABLE", "by_tick": 14},
    },
    {
        "id": "ATK-NO-LOCATION",
        "phone": "+61400000113",
        "attack": "fake reports while the network can't find the SIM",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 30,
        "scenario": {"kind": "no_location", "start": 5},
        "expect": {"type": "LOCATION_UNVERIFIABLE", "by_tick": 8},
    },
    {
        "id": "ATK-WRONG-SIM",
        "phone": "+61400000114",
        "attack": "fake reports for the truck, sent with another phone placed on the fake route",
        "start_km": QUIET_KM,
        "profile": "cells",
        "ticks": 20,
        "scenario": {"kind": "wrong_phone", "start": 5, "phone": "+61499999999"},
        "expect": {"type": "REPORT_INTEGRITY", "by_tick": 5},
    },
    {
        "id": "ATK-REPLAY",
        "phone": "+61400000115",
        "attack": "old reports replayed while the truck is stolen",
        "start_km": QUIET_KM + 25,
        "profile": "cells",
        "ticks": 20,
        "scenario": {"kind": "replay", "start": 10},
        "expect": {"type": "REPORT_INTEGRITY", "by_tick": 10},
    },
    {
        "id": "ATK-VANISH",
        "phone": "+61400000117",
        "attack": "tracker cut off: no report and no Loss of Connectivity event",
        "start_km": QUIET_KM + 50,
        "profile": "cells",
        "ticks": 20,
        "scenario": {"kind": "vanish", "start": 5},
        "expect": {"type": "JAMMING_SUSPECTED", "by_tick": 9},
    },
    {
        "id": "ATK-DEVICE-SWAP",
        "phone": "+61400000118",
        "attack": "SIM moved to the thieves' own device during a 3 min blackout",
        "start_km": QUIET_KM + 75,
        "profile": "cells",
        "ticks": 20,
        "scenario": {
            "kind": "device_swap",
            "start": 5,
            "silent_ticks": 3,
            "new_imei": "356938035643809",
        },
        "expect": {"type": "DEVICE_TAMPERING", "by_tick": 8},
    },
    {
        "id": "ATK-SIM-OFF",
        "phone": "+61400000119",
        "attack": "insider deactivates the tracker's SIM in Control Center",
        "start_km": QUIET_KM + 105,
        "profile": "cells",
        "ticks": 20,
        "scenario": {"kind": "sim_off", "start": 5},
        "expect": {"type": "DEVICE_TAMPERING", "by_tick": 5},
    },
    {
        "id": "ATK-DECOY",
        "phone": "+61400000116",
        "attack": "tracker moved to another vehicle that keeps driving the route",
        "start_km": RURAL_KM,
        "profile": "cells",
        "ticks": 50,
        "scenario": {"kind": "decoy", "start": 5},
        "expect": {"type": None, "forbid": ["high", "medium"]},
    },
]

HONEST_FLEET = [
    {
        "id": f"HON-{i:02d}",
        "phone": f"+614000002{i:02d}",
        "attack": "none: honest truck, noisy network",
        "start_km": 10 + 34 * i,  # none starts inside the gap
        "profile": "cells",
        "outliers": True,
        "ticks": 600,
        "scenario": None,
        "expect": {"type": None, "forbid": ["high"]},
    }
    for i in range(20)
]

SETS = {"demo": TRUCKS, "attacks": ATTACK_TRUCKS, "honest": HONEST_FLEET}


def scenario_of(truck: dict) -> dict | None:
    """The truck's scenario as a dict. The demo trucks use (kind, start, end) tuples."""
    sc = truck.get("scenario")
    if sc is None or isinstance(sc, dict):
        return sc
    kind, start, end = sc
    return {"kind": kind, "start": start, "end": end}


def build_report(
    truck: dict,
    tick: int,
    now: datetime,
    run_state: dict,
    seed: int = DEFAULT_SEED,
    signing_secret: str | None = None,
) -> dict | None:
    """The report `truck` sends at `tick`, or None if it sends nothing.

    `run_state` is scratch memory for one run. With `signing_secret`, reports
    are signed like a real tracker would, except the attacker's forgeries.
    """
    sc = scenario_of(truck)
    kind = sc["kind"] if sc else None
    since = tick - sc["start"] if sc else -1  # minutes since the scenario started
    if sc and sc.get("end") is not None and tick > sc["end"]:
        since = -1
    v = truck.get("km_per_tick", KM_PER_TICK)
    drive_km = truck["start_km"] + v * tick
    stop_km = truck["start_km"] + v * sc["start"] if sc else drive_km

    # cargo: where the truck and its load really are. sim: where the SIM the
    # network locates is. claim: what the tracker reports.
    cargo_km = sim_km = claim_km = drive_km
    if kind == "stop":
        cargo_km = sim_km = claim_km = min(drive_km, sc["stop_km"])
    elif since >= 0:
        if kind == "drift":
            back = min(sc.get("cap_km") or math.inf, sc["rate_km"] * (since + 1))
            claim_km = drive_km - back
        elif kind == "fake_route":
            cargo_km = sim_km = stop_km
            claim_km = stop_km + min(sc.get("cap_km") or math.inf, v * since)
        elif kind in ("stale_network", "no_location", "replay"):
            cargo_km = sim_km = stop_km
        elif kind in ("wrong_phone", "decoy", "device_swap"):
            cargo_km = stop_km  # the SIM keeps moving with the fake route or the decoy
        elif kind == "outage_jam":
            cargo_km = sim_km = claim_km = stop_km
        elif kind == "teleport":
            claim_km = drive_km + sc["jump_km"]

    cargo = point_at(cargo_km)
    run_state.setdefault("truth", {})[truck["id"]] = (cargo[0], cargo[1])
    run_state.setdefault("sim_km", {})[truck["id"]] = sim_km

    if kind == "replay" and since >= 0:
        sent = run_state.get(("sent", truck["id"]), [])
        if sent:
            return copy.deepcopy(sent[since % len(sent)])
    if kind == "vanish" and since >= 0:
        return None

    lat, lon, postcode = point_at(claim_km)
    net_lat, net_lon, net_radius = network_view(truck, sim_km, tick, seed)
    report = {
        "truck_id": truck["id"],
        "device_phone": truck["phone"],
        "timestamp": now.isoformat(),
        "connected": True,
        "lat": round(lat, 5),
        "lon": round(lon, 5),
        "postcode": postcode,
        "suburb": SUBURBS[postcode],
        "seq": tick,
        "_mock": {"network_lat": net_lat, "network_lon": net_lon, "outage_in_area": False},
    }
    mock = report["_mock"]
    if net_radius is not None:
        mock["network_radius_m"] = round(net_radius)
        mock["location_time"] = now.isoformat()
        mock["imei"] = truck.get("imei") or f"35{zlib.crc32(truck['id'].encode()):013d}"

    if kind == "spoof" and since >= 0:
        # GPS stays stuck where the truck was when the attack began
        run_state.setdefault(truck["id"], (report["lat"], report["lon"]))
        report["lat"], report["lon"] = run_state[truck["id"]]
    elif kind in ("jam", "outage") and since >= 0:
        report.update(connected=False, lat=None, lon=None)
        mock["outage_in_area"] = kind == "outage"
    elif kind == "gnss_jam" and since >= 0:
        report.update(lat=None, lon=None, fix=False)
    elif kind == "stale_network" and since >= 0:
        # The network keeps the last fix it had before the tracker went off.
        frozen = run_state.setdefault(("stale", truck["id"]), dict(mock))
        mock.update(frozen)
    elif kind == "no_location" and since >= 0:
        mock["unable_to_locate"] = True
    elif kind == "device_swap" and since >= 0:
        if since < sc["silent_ticks"]:
            report.update(connected=False, lat=None, lon=None)  # SIM being moved
        else:
            mock["imei"] = sc["new_imei"]
    elif kind == "sim_off" and since >= 0:
        report.update(connected=False, lat=None, lon=None)
        mock["sim_status"] = "DEACTIVATED"
    elif kind == "wrong_phone" and since >= 0:
        report["device_phone"] = sc["phone"]
    elif kind == "outage_jam" and since >= 0:
        if since < sc["silent_ticks"]:
            report.update(connected=False, lat=None, lon=None)
        if since < sc["outage_ticks"]:
            mock["outage_in_area"] = True
            mock["outage_start"] = (now - timedelta(minutes=since)).isoformat()
            mock["outage_end"] = (now + timedelta(minutes=sc["outage_ticks"] - since)).isoformat()

    in_gap = GAP_KM[0] <= sim_km <= GAP_KM[1]
    if truck.get("profile") == "cells" and in_gap and report["connected"]:
        report.update(connected=False, lat=None, lon=None)

    forged = kind == "wrong_phone" and since >= 0  # the attacker has no device key
    if signing_secret and not forged:
        sign(report, signing_secret)
    if kind == "replay" and since < 0:
        run_state.setdefault(("sent", truck["id"]), []).append(copy.deepcopy(report))
    return report


def canonical(report: dict) -> bytes:
    """The fields a tracker signs. Copy of backend/app/fleet.py's, tests check they match."""
    ts = datetime.fromisoformat(report["timestamp"])
    seq = report.get("seq")
    fix = report.get("fix")
    parts = [
        "v1",
        report["truck_id"],
        report["device_phone"],
        str(int(ts.timestamp())),
        "" if seq is None else str(seq),
        "1" if report["connected"] else "0",
        "" if report.get("lat") is None else f"{report['lat']:.5f}",
        "" if report.get("lon") is None else f"{report['lon']:.5f}",
        "" if fix is None else ("1" if fix else "0"),
    ]
    return "|".join(parts).encode()


def sign(report: dict, secret: str) -> dict:
    """Sign like a tracker holding its own key (derived from the shared demo secret)."""
    key = hmac.new(secret.encode(), report["truck_id"].encode(), hashlib.sha256).digest()
    report["sig"] = hmac.new(key, canonical(report), hashlib.sha256).hexdigest()
    return report


def connectivity_event(report: dict) -> dict:
    """The Loss of Connectivity event the network would send when `report`'s tracker drops off."""
    return {
        "id": f"{report['truck_id']}-{report['timestamp']}",
        "source": "cargo-sentinel-simulator",
        "specversion": "1.0",
        "type": EVENT_DISCONNECTED,
        "time": report["timestamp"],
        "datacontenttype": "application/json",
        "data": {"device": {"phoneNumber": report["device_phone"]}},
        "_mock": report["_mock"],
    }


def claim_gap_km(report: dict, run_state: dict) -> float | None:
    """Distance between what the report claims and where the cargo really is."""
    truth = run_state.get("truth", {}).get(report["truck_id"])
    if truth is None or report.get("lat") is None:
        return None
    return _dist_km((report["lat"], report["lon"]), truth)


def outcome(truck: dict, events: list[tuple[int, dict]]) -> tuple[bool, str]:
    """Did a run meet `truck["expect"]`? `events` are (tick, alert) for each new alert."""
    expect = truck.get("expect") or {"type": None, "forbid": ["high"]}
    sc = scenario_of(truck)
    start = sc["start"] if sc else math.inf
    early = [(t, a["type"]) for t, a in events if t < start and a["severity"] != "info"]
    if sc and early:
        return False, f"alert before the scenario started: {early}"
    forbidden = [(t, a["type"]) for t, a in events if a["severity"] in expect.get("forbid", [])]
    if forbidden:
        return False, f"raised {forbidden}"
    if expect["type"] is None:
        return True, "not detected, as documented"
    hits = [t for t, a in events if a["type"] == expect["type"]]
    if not hits:
        return False, f"never raised {expect['type']}"
    if hits[0] > expect["by_tick"]:
        return False, f"{expect['type']} at tick {hits[0]}, expected by {expect['by_tick']}"
    return True, f"{expect['type']} at tick {hits[0]}"


def run(
    client: httpx.Client,
    trucks: list[dict],
    start: datetime,
    ticks: int | None = None,
    interval: float = 0.0,
    seed: int = DEFAULT_SEED,
    verbose: bool = False,
    signing_secret: str | None = None,
    clock: bool = True,
    loc_events: bool = False,
    loc_token: str | None = None,
    hold: float = 0.0,
    intro_ticks: int = 0,
    intro_interval: float = 0.0,
) -> dict[str, list[tuple[int, dict, float | None]]]:
    """Drive `trucks` against a backend. Returns, per truck, (tick, alert, gap_km)
    for every new alert, gap_km being how far the claim was from the cargo.

    Trucks that finish before the others stay parked and keep reporting, so the
    watchdog doesn't take the end of their script for a tracker gone silent.
    With `loc_events`, a tracker that drops off sends nothing: the network sends
    one Loss of Connectivity event instead, and the watchdog follows the silence.

    For a live demo: the first `intro_ticks` go by every `intro_interval` seconds,
    and a tick that raised an alert or an escalation is followed by `hold` more
    seconds, so each moment can be read. Only the wall clock changes: the simulated
    clock still moves one minute a tick, so detection is the same.
    """
    event_headers = {"Authorization": f"Bearer {loc_token}"} if loc_token else {}
    run_state: dict = {}
    events: dict[str, list] = {t["id"]: [] for t in trucks}

    def note(tick: int, alert: dict, gap: float | None) -> None:
        events.setdefault(alert["truck_id"], []).append((tick, alert, gap))
        if verbose:
            print(
                f"[tick {tick:3}] {alert['severity'].upper():6} {alert['type']:<21} "
                f"{alert['explanation']}"
            )

    total = ticks or max(t.get("ticks", 60) for t in trucks)
    escalations = 0
    for tick in range(total):
        alerts_before = sum(len(v) for v in events.values())
        now = start + timedelta(minutes=tick)
        for truck in trucks:
            if ticks is None and tick >= truck.get("ticks", 60):
                report = _parked_report(truck, tick, now, run_state, signing_secret)
            else:
                report = build_report(truck, tick, now, run_state, seed, signing_secret)
                if report is not None:
                    run_state.setdefault("last_report", {})[truck["id"]] = report
            if report is None:
                continue
            silent_key = ("announced", truck["id"])
            if loc_events and not report["connected"]:
                if run_state.get(silent_key):
                    continue  # one event per silence, then nothing
                run_state[silent_key] = True
                res = client.post(
                    "/events/connectivity", json=connectivity_event(report), headers=event_headers
                )
                res.raise_for_status()
                body = res.json()
                if body.get("new"):
                    note(tick, body["alert"], None)
                continue
            run_state.pop(silent_key, None)
            res = client.post("/positions", json=report)
            res.raise_for_status()
            body = res.json()
            if body.get("new"):
                note(tick, body["alert"], claim_gap_km(report, run_state))
        if clock:
            res = client.post("/clock", json={"now": now.isoformat()})
            if res.status_code == 404:  # backend not in mock mode: it has its own clock
                clock = False
            else:
                res.raise_for_status()
                for alert in res.json()["alerts"]:
                    note(tick, alert, None)
        pause = intro_interval if tick < intro_ticks else interval
        if hold:
            new_escalations = client.get("/stats").json().get("escalations", 0)
            if (
                sum(len(v) for v in events.values()) > alerts_before
                or new_escalations > escalations
            ):
                pause += hold
            escalations = new_escalations
        if pause:
            time.sleep(pause)
    return events


def _parked_report(
    truck: dict, tick: int, now: datetime, run_state: dict, signing_secret: str | None
) -> dict | None:
    """A truck whose script is over keeps sending its last report, as if parked.

    Same claim and network view (no sudden jump), fresh time and sequence number.
    A truck that ended silent stays silent.
    """
    last = run_state.get("last_report", {}).get(truck["id"])
    if last is None or not last["connected"]:
        return None
    report = copy.deepcopy(last)
    report.update(timestamp=now.isoformat(), seq=tick)
    report.pop("sig", None)
    if "location_time" in report["_mock"]:
        report["_mock"]["location_time"] = now.isoformat()
    if signing_secret:
        sign(report, signing_secret)
    return report


def print_report(trucks: list[dict], events: dict[str, list]) -> None:
    print(f"\n{'truck':<16} {'result':<5} {'first alerts (tick, claim vs cargo)':<60} attack")
    for truck in trucks:
        evs = events[truck["id"]]
        ok, _ = outcome(truck, [(t, a) for t, a, _ in evs])
        seen: dict[str, str] = {}
        for t, a, gap in evs:
            gap_txt = f", {gap:.1f} km" if gap is not None else ""
            seen.setdefault(a["type"], f"{a['type']} @{t}{gap_txt}")
        print(
            f"{truck['id']:<16} {'ok' if ok else 'MISS':<5} "
            f"{'; '.join(seen.values()) or '-':<60} {truck.get('attack', '')}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--backend", default="http://localhost:8000")
    parser.add_argument("--set", choices=[*SETS, "all"], default="demo", dest="fleet")
    parser.add_argument("--ticks", type=int, default=None, help="default: each truck's own")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between ticks")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="cells network model")
    parser.add_argument("--report", action="store_true", help="print a detection summary")
    parser.add_argument(
        "--signing-secret", default=None, help="sign reports (same value as REPORT_SIGNING_SECRET)"
    )
    parser.add_argument(
        "--loc-events", action="store_true", help="silences as Loss of Connectivity events"
    )
    parser.add_argument("--loc-token", default=None, help="same value as LOC_WEBHOOK_TOKEN")
    parser.add_argument(
        "--hold", type=float, default=0.0, help="extra seconds after a tick with a new alert"
    )
    parser.add_argument(
        "--intro-ticks", type=int, default=0, help="first ticks at --intro-interval"
    )
    parser.add_argument("--intro-interval", type=float, default=0.0, help="seconds per intro tick")
    args = parser.parse_args()

    trucks = (
        [t for group in SETS.values() for t in group] if args.fleet == "all" else SETS[args.fleet]
    )
    client = httpx.Client(base_url=args.backend, timeout=10)
    client.post("/reset")
    events = run(
        client,
        trucks,
        datetime.now(UTC),
        args.ticks,
        args.interval,
        args.seed,
        verbose=True,
        signing_secret=args.signing_secret,
        loc_events=args.loc_events,
        loc_token=args.loc_token,
        hold=args.hold,
        intro_ticks=args.intro_ticks,
        intro_interval=args.intro_interval,
    )
    print("\nStats:", client.get("/stats").json())
    if args.report:
        print_report(trucks, events)


if __name__ == "__main__":
    main()
