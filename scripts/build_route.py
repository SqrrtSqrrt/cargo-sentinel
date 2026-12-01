"""Build simulator/pacific_highway.json, the road the simulated trucks drive on.

The geometry is the driving route Brisbane -> Sydney from the OSRM demo server,
built on OpenStreetMap data (© OpenStreetMap contributors, ODbL). Fetch it once:

    curl -o route.json "https://router.project-osrm.org/route/v1/driving/\\
153.0251,-27.4698;151.2093,-33.8688?overview=full&geometries=geojson"
    python scripts/build_route.py route.json

The script simplifies the line (Ramer-Douglas-Peucker, 40 m) and writes
[lat, lon] points rounded to ~1 m. Standard library only.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "simulator" / "pacific_highway.json"
TOLERANCE_M = 40


def _xy(lat: float, lon: float, lat0: float) -> tuple[float, float]:
    """Metres on a local flat projection, good enough for simplifying a road."""
    return lon * 111_320 * math.cos(math.radians(lat0)), lat * 111_320


def simplify(points: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    lat0 = sum(p[0] for p in points) / len(points)
    xy = [_xy(lat, lon, lat0) for lat, lon in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        seg = math.hypot(bx - ax, by - ay) or 1e-9
        best, far = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            d = abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / seg
            if d > best:
                best, far = d, i
        if best > tol:
            keep[far] = True
            stack += [(a, far), (far, b)]
    return [p for p, k in zip(points, keep, strict=True) if k]


def main() -> None:
    route = json.loads(Path(sys.argv[1]).read_text())["routes"][0]
    points = [(lat, lon) for lon, lat in route["geometry"]["coordinates"]]
    slim = simplify(points, TOLERANCE_M)
    OUT.write_text(
        json.dumps(
            {
                "source": "OSRM driving route on OpenStreetMap data, (c) OpenStreetMap "
                "contributors, ODbL. Rebuilt by scripts/build_route.py.",
                "points": [[round(lat, 5), round(lon, 5)] for lat, lon in slim],
            },
            separators=(",", ":"),
        )
    )
    km = route["distance"] / 1000
    print(f"{OUT.relative_to(ROOT)}: {len(points)} -> {len(slim)} points, {km:.0f} km")


if __name__ == "__main__":
    main()
