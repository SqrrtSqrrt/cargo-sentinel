"""First day on the Telstra sandbox: answer docs/sandbox-checklist.md in one run.

Runs the checks V1-V8 and V12 against the real APIs, prints what each one
found, writes a JSON report, and saves every raw answer as a fixture (phone
numbers masked, coordinates rounded) so the tests can replay it.

Needs TELSTRA_MODE=sandbox and a token or credentials in .env (see .env.example).
Every call goes through backend/app/telstra_client.py, with its timeouts.

Usage:
    python scripts/sandbox_check.py --phone +614XXXXXXXX
    python scripts/sandbox_check.py --phone +614... --offline-phone +614... \\
        --postcode 2450 --sink-url https://your-tunnel.example/events/connectivity \\
        --iccid 8961...
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import telstra_client as tc  # noqa: E402
from app.config import TELSTRA_APIS, settings  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "telstra" / "recorded"
PHONE_RE = re.compile(r"\+?\d{8,15}")


def anonymize(value):
    """Mask phone numbers and ICCIDs, round coordinates to about 1 km."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in ("latitude", "longitude") and isinstance(item, int | float):
                out[key] = round(item, 2)
            else:
                out[key] = anonymize(item)
        return out
    if isinstance(value, list):
        return [anonymize(item) for item in value]
    if isinstance(value, str):
        return PHONE_RE.sub(lambda m: m.group(0)[:4] + "0" * (len(m.group(0)) - 4), value)
    return value


class Recorder:
    def __init__(self, save: bool):
        self.save = save
        self.calls: list[dict] = []

    def record(self, name: str, result) -> dict:
        exchange = anonymize(dict(tc.last_exchange))
        entry = {"name": name, "result": repr(result), **exchange}
        self.calls.append(entry)
        if self.save and "response" in exchange:
            FIXTURES.mkdir(parents=True, exist_ok=True)
            (FIXTURES / f"{name}.json").write_text(json.dumps(exchange["response"], indent=2))
        return entry


def check(args, rec: Recorder) -> dict:
    """Run every check and return the findings, keyed by checklist item."""
    found: dict = {}

    # V9: can we get a token for each API? (Tokens are never printed.)
    auth = {}
    for api in TELSTRA_APIS:
        token = tc._token(api)
        if isinstance(token, tc.NetworkUnavailable):
            auth[api] = token.reason
        else:
            auth[api] = (
                f"static TELSTRA_{api}_TOKEN"
                if tc.TOKENS.get(api)
                else "static TELSTRA_TOKEN"
                if tc.TOKEN
                else "token obtained"
            )
    found["V9_auth"] = auth

    lat, lon = args.lat, args.lon

    # V1 + V4: paths work, what Retrieval returns, over several calls
    fixes, ages, latencies = [], [], []
    for i in range(args.repeat):
        fix = tc.retrieve_location(args.phone, None, max_age_s=60)
        entry = rec.record(f"retrieve_{i}", fix)
        latencies.append(entry.get("elapsed_ms"))
        if isinstance(fix, tc.NetworkPosition):
            fixes.append(fix)
            if fix.last_location_time:
                ages.append((datetime.now(UTC) - fix.last_location_time).total_seconds())
    found["V1_retrieve_path"] = f"{tc.RETRIEVE_PATH}: {rec.calls[0].get('status')}"
    if fixes:
        lat, lon = lat or fixes[0].lat, lon or fixes[0].lon
        radii = sorted(round(f.radius_m) for f in fixes)
        found["V4_radius_m"] = {
            "min": radii[0],
            "median": statistics.median(radii),
            "max": radii[-1],
        }
        found["V4_area_types"] = sorted({f.area_type for f in fixes})
        found["V4_fix_age_s"] = (
            {"min": round(min(ages)), "max": round(max(ages))} if ages else "no lastLocationTime"
        )
    fresh = tc.retrieve_location(args.phone, None, max_age_s=0)
    rec.record("retrieve_max_age_0", fresh)
    found["V4_max_age_0"] = repr(fresh)

    # V1 + V3: Verification path, and the smallest radius accepted
    if lat is not None:
        accepted = {}
        for radius in (500, 1000, 2000, 5000):
            result = tc.verify_location(args.phone, lat, lon, radius, None, max_age_s=60)
            rec.record(f"verify_r{radius}", result)
            accepted[radius] = getattr(result, "result", None) or result.reason
        found["V1_verify_path"] = f"{tc.VERIFY_PATH}: {rec.calls[-1].get('status')}"
        found["V3_radius_answers"] = accepted

    # V2: what an unreachable device gives
    if args.offline_phone and lat is not None:
        result = tc.verify_location(args.offline_phone, lat, lon, 2000, None)
        rec.record("verify_offline", result)
        found["V2_offline_device"] = repr(result)

    # V6: latency
    values = [v for v in latencies if isinstance(v, int)]
    if values:
        found["V6_latency_ms"] = {"median": statistics.median(values), "max": max(values)}

    # V7: Network Availability format
    if args.postcode:
        outages = tc.outages(args.postcode, None, args.suburb)
        rec.record("outages", outages)
        found["V7_outages"] = repr(outages)

    # V8: Loss of Connectivity subscription
    if args.sink_url:
        sub = tc.subscribe_connectivity(args.phone, args.sink_url, settings.loc_webhook_token)
        rec.record("subscribe_connectivity", sub)
        found["V8_subscription"] = repr(sub)

    # V12: Cisco Control Center
    if args.iccid:
        details = tc.device_details(args.iccid, None)
        rec.record("control_center_device", details)
        found["V12_control_center"] = repr(details)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--phone", required=True, help="a test SIM that is switched on")
    parser.add_argument("--offline-phone", help="a test SIM that is switched off (V2)")
    parser.add_argument("--lat", type=float, help="where the test SIM is (default: its fix)")
    parser.add_argument("--lon", type=float)
    parser.add_argument("--postcode", help="a postcode to query for outages (V7)")
    parser.add_argument("--suburb", help="the suburb of that postcode (V7)")
    parser.add_argument("--sink-url", help="public URL of POST /events/connectivity (V8)")
    parser.add_argument("--iccid", help="ICCID of the test SIM, for Control Center (V12)")
    parser.add_argument("--repeat", type=int, default=10, help="retrievals for V4 and V6")
    parser.add_argument("--report", default="sandbox-report.json")
    parser.add_argument("--no-save", action="store_true", help="don't write fixtures")
    args = parser.parse_args(argv)

    if tc.MODE != "sandbox":
        print("Set TELSTRA_MODE=sandbox and a Telstra token in .env first.", file=sys.stderr)
        return 2
    rec = Recorder(save=not args.no_save)
    found = check(args, rec)
    for key, value in found.items():
        print(f"{key:24} {value}")
    report = {"run_at": datetime.now(UTC).isoformat(), "found": found, "calls": rec.calls}
    Path(args.report).write_text(json.dumps(anonymize(report), indent=2, default=str))
    print(f"\nFull report: {args.report}. Raw answers: {FIXTURES}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
