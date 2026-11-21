"""Which tracker belongs to which truck, kept on the server.

The Telstra checks are only as good as the phone number they are run on.
If that number came from the report itself, anyone could send a fake
position for a truck along with the number of a phone sitting at that
position, and the network would confirm it. So the number is looked up
here, and a report sent with another number is rejected.

In production this table comes from device provisioning. For the demo the
four scripted trucks are preloaded, and any other truck is bound to the
first number it reports with (trust on first use).

Reports can also be signed. Each tracker holds its own key, derived here
from REPORT_SIGNING_SECRET and the truck id, so a key pulled out of one
tracker can only forge reports for that truck. In production the key would
live in the tracker's secure element.
"""

from __future__ import annotations

import hashlib
import hmac

from .config import settings
from .telstra_client import parse_time

PRELOADED = {
    "TRK-001": "+61400000001",
    "TRK-002": "+61400000002",
    "TRK-003": "+61400000003",
    "TRK-004": "+61400000004",
}

# ICCID of each truck's SIM, for Cisco Control Center (keyed by ICCID). Fill
# from provisioning; without it the IMEI check is skipped in sandbox mode.
ICCIDS: dict[str, str] = {}

SIGNING_SECRET = settings.report_signing_secret

_bound: dict[str, str] = {}


def expected_phone(truck_id: str, reported_phone: str) -> str:
    """The SIM registered for this truck. Binds unknown trucks on first use."""
    if truck_id in PRELOADED:
        return PRELOADED[truck_id]
    return _bound.setdefault(truck_id, reported_phone)


def registered_phone(truck_id: str) -> str | None:
    return PRELOADED.get(truck_id) or _bound.get(truck_id)


def truck_for_phone(phone: str | None) -> str | None:
    """Which truck a SIM belongs to, for events the network sends by phone number."""
    if not phone:
        return None
    for table in (PRELOADED, _bound):
        for truck_id, registered in table.items():
            if registered == phone:
                return truck_id
    return None


def iccid(truck_id: str) -> str | None:
    return ICCIDS.get(truck_id)


def device_key(truck_id: str) -> bytes | None:
    """The truck's signing key, or None when signing is off."""
    if not SIGNING_SECRET:
        return None
    return hmac.new(SIGNING_SECRET.encode(), truck_id.encode(), hashlib.sha256).digest()


def canonical(report: dict) -> bytes:
    """The fields a tracker signs. simulator/simulate.py has a copy that must match."""
    ts = parse_time(report["timestamp"])
    seq = report.get("seq")
    fix = report.get("fix")
    parts = [
        "v1",
        report["truck_id"],
        report["device_phone"],
        str(int(ts.timestamp())) if ts else "",
        "" if seq is None else str(seq),
        "1" if report["connected"] else "0",
        "" if report.get("lat") is None else f"{report['lat']:.5f}",
        "" if report.get("lon") is None else f"{report['lon']:.5f}",
        "" if fix is None else ("1" if fix else "0"),
    ]
    return "|".join(parts).encode()


def signature_ok(report: dict) -> bool | None:
    """True or False when signing is on, None when it is off."""
    key = device_key(report["truck_id"])
    if key is None:
        return None
    sig = report.get("sig")
    if not isinstance(sig, str):
        return False
    expected = hmac.new(key, canonical(report), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def reset() -> None:
    _bound.clear()
