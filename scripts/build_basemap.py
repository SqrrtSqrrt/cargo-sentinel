"""Build dashboard/basemap.json, the offline map drawn under the online tiles.

OpenStreetMap's tile policy forbids downloading tiles for offline use, so the
dashboard carries its own small map of eastern Australia instead: land, state
borders, major roads and towns, from Natural Earth (public domain,
https://www.naturalearthdata.com). The online tiles cover it when they load;
without internet it is what the map shows.

Run once, only to rebuild the file (needs shapely, not a project dependency):

    pip install shapely
    python scripts/build_basemap.py path/to/natural-earth-geojson/

The folder must hold these files from
https://github.com/nvkelso/natural-earth-vector/tree/master/geojson:
ne_10m_land, ne_10m_admin_1_states_provinces_lines, ne_10m_roads and
ne_10m_populated_places_simple (.geojson).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from shapely.geometry import box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dashboard" / "basemap.json"
BBOX = box(138.0, -42.0, 162.0, -18.0)  # lon/lat: Queensland, NSW, Victoria's coast
SIMPLIFY_DEG = 0.004  # ~400 m, finer than the map ever needs below zoom 10
DECIMALS = 3  # ~100 m
ROAD_TYPES = {"Major Highway", "Secondary Highway"}
MAX_PLACE_RANK = 7  # Natural Earth scalerank: 0 = world city


def rounded(geom: dict) -> dict:
    def walk(c):
        if isinstance(c[0], int | float):
            return [round(c[0], DECIMALS), round(c[1], DECIMALS)]
        return [walk(x) for x in c]

    return {"type": geom["type"], "coordinates": walk(geom["coordinates"])}


def clipped(path: Path, keep=lambda props: True, props_out=lambda props: {}) -> dict:
    features = []
    for f in json.loads(path.read_text())["features"]:
        props = f["properties"] or {}
        if not keep(props):
            continue
        geom = shape(f["geometry"])
        if not geom.intersects(BBOX):
            continue
        geom = geom.intersection(BBOX)
        if geom.geom_type != "Point":
            geom = geom.simplify(SIMPLIFY_DEG, preserve_topology=True)
        if geom.is_empty:
            continue
        features.append(
            {"type": "Feature", "properties": props_out(props), "geometry": rounded(mapping(geom))}
        )
    return {"type": "FeatureCollection", "features": features}


def main() -> None:
    src = Path(sys.argv[1])
    basemap = {
        "source": "Natural Earth (public domain), https://www.naturalearthdata.com",
        "land": clipped(src / "ne_10m_land.geojson"),
        "states": clipped(
            src / "ne_10m_admin_1_states_provinces_lines.geojson",
            keep=lambda p: p.get("adm0_a3") == "AUS" or p.get("ADM0_A3") == "AUS",
        ),
        "roads": clipped(
            src / "ne_10m_roads.geojson",
            keep=lambda p: p.get("type") in ROAD_TYPES and p.get("continent") == "Oceania",
            props_out=lambda p: {"major": p["type"] == "Major Highway" and p["scalerank"] <= 4},
        ),
        "places": clipped(
            src / "ne_10m_populated_places_simple.geojson",
            keep=lambda p: p.get("adm0_a3") == "AUS" and p.get("scalerank", 99) <= MAX_PLACE_RANK,
            props_out=lambda p: {"name": p["name"], "rank": p["scalerank"]},
        ),
    }
    OUT.write_text(json.dumps(basemap, separators=(",", ":")))
    counts = {k: len(v["features"]) for k, v in basemap.items() if isinstance(v, dict)}
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size // 1024} KB, {counts}")


if __name__ == "__main__":
    main()
