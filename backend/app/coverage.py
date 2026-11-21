"""Known mobile coverage gaps along the routes.

A tracker that goes silent inside one of these is probably just out of
coverage, so the engine gives it time before calling it jamming: the usual
crossing time times a safety factor (see rules.GAP_DEADLINE_FACTOR).

The list below is demo data that matches the simulator's gap (route km 420
to 435). In production it would be learned from the fleet: where honest
trucks lose signal, and how long they take to come back.
"""

from __future__ import annotations

from dataclasses import dataclass

from .telstra_client import haversine_m


@dataclass(frozen=True)
class CoverageGap:
    name: str
    lat: float
    lon: float
    # Covers the gap plus a margin for the last report sent before it.
    radius_m: float
    # The gap itself: a truck with signal in here proves the gap is not total.
    core_radius_m: float
    # 95th percentile of the time honest trucks take to cross it.
    crossing_p95_min: float


KNOWN_GAPS = [
    CoverageGap(
        name="the Pacific Highway gap south of Coffs Harbour (simulator km 420-435)",
        lat=-31.01173,
        lon=152.97916,
        # Half the gap (7.5 km) plus 4.5 km: three reports at 90 km/h before it.
        radius_m=12_000,
        core_radius_m=7_500,
        crossing_p95_min=12,
    ),
]


def gap_near(lat: float, lon: float) -> CoverageGap | None:
    for gap in KNOWN_GAPS:
        if haversine_m(lat, lon, gap.lat, gap.lon) <= gap.radius_m:
            return gap
    return None
