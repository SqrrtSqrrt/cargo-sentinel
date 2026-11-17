"""Thin wrapper around the four Telstra IoT Fest APIs.

Two modes, picked with the TELSTRA_MODE environment variable:

- "mock" (default): no network calls. Answers are built from the `_mock`
  block the simulator attaches to each position, so the whole demo runs
  offline.
- "sandbox": real calls to the Telstra TDev sandbox. The endpoint paths and
  payloads below follow the CAMARA specs the APIs are based on. Check them
  against the curl commands generated in the sandbox and adjust if needed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import httpx

from .config import settings

MODE = settings.telstra_mode
BASE_URL = settings.telstra_base_url
TOKEN = settings.telstra_token

# Distance (metres) above which a reported GPS fix no longer matches the
# network position in mock mode.
MOCK_MATCH_RADIUS_M = 2000


@dataclass
class NetworkPosition:
    lat: float
    lon: float
    radius_m: float


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _headers() -> dict:
    return {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


# --- Location Verification --------------------------------------------------


def verify_location(phone: str, lat: float, lon: float, radius_m: int, mock: dict | None) -> str:
    """Is the device inside a circle around (lat, lon)?

    Returns "TRUE", "FALSE", "PARTIAL" or "UNKNOWN" (CAMARA verificationResult).
    """
    if MODE == "mock":
        if not mock or "network_lat" not in mock:
            return "UNKNOWN"
        d = haversine_m(lat, lon, mock["network_lat"], mock["network_lon"])
        if d <= MOCK_MATCH_RADIUS_M:
            return "TRUE"
        if d <= MOCK_MATCH_RADIUS_M * 3:
            return "PARTIAL"
        return "FALSE"

    # TODO: confirm path against the sandbox curl command
    body = {
        "device": {"phoneNumber": phone},
        "area": {
            "areaType": "CIRCLE",
            "center": {"latitude": lat, "longitude": lon},
            "radius": radius_m,
        },
    }
    r = httpx.post(
        f"{BASE_URL}/location-verification/v1/verify", json=body, headers=_headers(), timeout=10
    )
    r.raise_for_status()
    return r.json().get("verificationResult", "UNKNOWN")


# --- Location Retrieval -----------------------------------------------------


def retrieve_location(phone: str, mock: dict | None) -> NetworkPosition | None:
    """Where does the network think the device is?"""
    if MODE == "mock":
        if not mock or "network_lat" not in mock:
            return None
        return NetworkPosition(mock["network_lat"], mock["network_lon"], 1500)

    # TODO: confirm path against the sandbox curl command
    body = {"device": {"phoneNumber": phone}, "maxAge": 120}
    r = httpx.post(
        f"{BASE_URL}/location-retrieval/v0/retrieve", json=body, headers=_headers(), timeout=10
    )
    r.raise_for_status()
    area = r.json().get("area", {})
    centre = area.get("center", {})
    if not centre:
        return None
    return NetworkPosition(centre["latitude"], centre["longitude"], area.get("radius", 0))


# --- Network Availability ---------------------------------------------------


def outage_in_area(postcode: str | None, mock: dict | None) -> bool:
    """Is there a planned or unplanned Telstra outage in this area right now?"""
    if MODE == "mock":
        return bool(mock and mock.get("outage_in_area"))

    # TODO: confirm path and query params against the sandbox curl command
    r = httpx.get(
        f"{BASE_URL}/network-availability/v1/outages",
        params={"postcode": postcode},
        headers=_headers(),
        timeout=10,
    )
    r.raise_for_status()
    return len(r.json().get("outages", [])) > 0


# --- Loss of Connectivity ---------------------------------------------------
# In production this API pushes an event when a device drops off the network.
# In this prototype the simulator sends `connected: false` instead, and the
# detection engine treats that as the Loss of Connectivity signal. When the
# sandbox is wired in, a webhook endpoint (POST /events/connectivity) can
# receive the real events and feed the same rule.
