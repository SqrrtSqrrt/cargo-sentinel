"""Detection engine: Signal -> Insight -> Decision.

Each incoming position goes through `evaluate()`, which calls the Telstra
APIs it needs and returns either None (nothing to report) or an alert dict
that matches contracts/alert.schema.json.

How it decides (docs/threat-model.md has the reasoning and the limits):

0. Integrity. `check_integrity()` runs first (main.py calls it): the report
   must come from the SIM registered for the truck, and must not be older
   than the last one. A failure is a REPORT_INTEGRITY alert straight away.
1. Evidence. Each report earns points: negative when the Telstra network
   confirms the GPS, positive when it contradicts it or when the GPS track
   itself is implausible. Distances are divided by the network's own radius,
   so the same rule works in a city (radius ~1 km) and in the bush (~10 km).
2. Score. Points add up per truck over time, so one noisy reading can't
   raise an alert but a lie that persists does. Levels: NORMAL, then WATCH
   (LOCATION_UNCERTAIN, medium) at WATCH_SCORE, then ALERT (GPS_SPOOFING,
   high) at ALERT_SCORE. ALERT stays until an operator acknowledges it.
3. Silences. When a tracker drops off, a known Telstra outage or a known
   coverage gap buys it time, with a deadline. With no excuse, or past the
   deadline, it is treated as jamming.

Every threshold is at the top of this file. They are first guesses, to be
calibrated on real network fixes (docs/sandbox-checklist.md, V4 and V5).
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import agent, coverage, dispatch
from . import telstra_client as telstra
from .telstra_client import NetworkPosition, NetworkUnavailable, VerifyResult, haversine_m

# --- Comparing the GPS with the network ----------------------------------------
# Smallest circle we ask Location Verification about. CAMARA lets operators
# impose a minimum (the spec's example is 1000 m); Telstra's is unknown (V3).
VERIFY_MIN_RADIUS_M = 2000
# Network fixes are requested at most this old (CAMARA maxAge, seconds).
FRESH_FIX_S = 60
# A fix older than this says nothing about where the truck is now.
MAX_FIX_AGE_S = 300
# A Location Verification TRUE is trusted as a shortcut only if this fresh.
VERIFY_SHORTCUT_MAX_AGE_S = 60
# Re-run Location Retrieval at least every N reports, to keep the radius current.
RETRIEVAL_REFRESH_REPORTS = 10
# GPS error added to the network radius.
GPS_ERROR_M = 50
# Fastest a truck plausibly moves (heavy vehicles are limited to 100 km/h), m/s.
MAX_TRUCK_SPEED_MS = 28
# Points for q = distance / effective network radius: (upper bound of q, points).
# Above the last bound the evidence is decisive. Assumes the radius covers the
# device ~95% of the time (V5); if it is ~68%, raise 1.5 and 3 to ~2.5 and ~4.
MISMATCH_BANDS = ((1.0, -2), (1.5, 1), (3.0, 3))
DECISIVE_POINTS = 6

# --- Is the GPS track itself plausible? ---------------------------------------
IMPLAUSIBLE_SPEED_KMH = 130
IMPLAUSIBLE_MIN_JUMP_M = 1_000
TELEPORT_SPEED_KMH = 250
TELEPORT_MIN_JUMP_M = 10_000
# Identical coordinates this many reports in a row, while the network moved.
FROZEN_AFTER_REPORTS = 3

# --- Score and levels ------------------------------------------------------
WATCH_SCORE = 3
ALERT_SCORE = 6
MAX_SCORE = 20
LEAVE_WATCH_AFTER_CONSISTENT = 5
UNVERIFIABLE_AFTER_REPORTS = 3

# --- Silences ----------------------------------------------------------------
# How long after a Telstra outage ends a tracker gets to reconnect.
OUTAGE_GRACE = timedelta(minutes=15)
# An outage only excuses a silence if it started before it (or about then).
OUTAGE_START_TOLERANCE = timedelta(minutes=5)
# Network technologies the trackers use (LTE-M rides on 4G). An outage tagged
# with another technology only, such as 5G, does not explain their silence.
TRACKER_TECHNOLOGIES = {"4G", "LTE", "LTE-M", "NB-IOT", "CAT-M1"}
# When an outage comes with its affected area, the truck must be in it, give or take this.
OUTAGE_AREA_MARGIN_M = 3_000
# Deadline in a coverage gap = usual crossing time (p95) times this.
GAP_DEADLINE_FACTOR = 1.5
# The last network-confirmed position must be this recent to place a truck in a gap.
TRUSTED_POSITION_MAX_AGE = timedelta(minutes=10)

# No report and no Loss of Connectivity event for this long: the watchdog
# treats the tracker as silent (3 missed reports at one a minute, H4).
WATCHDOG_SILENCE = timedelta(minutes=3)
# A silent truck is re-checked at most this often.
WATCHDOG_EVERY = timedelta(minutes=1)
# On reconnection the truck must be reachable from where it went silent.
RECONNECT_SPEED_KMH = 110
RECONNECT_MIN_JUMP_M = 2_000

# --- Device (Cisco Control Center) ---------------------------------------------
# How often the SIM's device (IMEI) and status are checked while all is well.
# Also checked when a silence starts and when the tracker comes back.
DEVICE_CHECK_EVERY = timedelta(minutes=30)
# Control Center SIM statuses that mean "in service" (to confirm, V12).
ACTIVE_SIM_STATUSES = {"ACTIVATED"}

# --- Fleet consensus -----------------------------------------------------------
# Another truck had signal inside a "known gap" this recently: no grace period.
GAP_CONTRADICTED_WITHIN = timedelta(minutes=30)
# Enough other trucks went silent around the same place and time: probably a
# dead zone that is not on the map yet, so it is treated like a gap.
FLEET_SILENCE_WINDOW = timedelta(minutes=10)
FLEET_SILENCE_RADIUS_M = 10_000
FLEET_SILENCE_MIN_OTHERS = 2
UNMAPPED_GAP_DEADLINE_MIN = 20
FLEET_MEMORY = timedelta(minutes=60)
# A truck counts as dead-zone evidence only if it looked healthy before going
# silent: no alert level, no device problem, no report rejected this recently.
# Otherwise several trucks attacked at the same place would manufacture a
# "dead zone" and buy each other a grace period.
HEALTHY_SINCE_REJECTION = timedelta(minutes=30)

# --- Integrity ---------------------------------------------------------------
# Only checked against real devices (sandbox): the simulator runs its own clock.
MAX_CLOCK_SKEW = timedelta(minutes=5)

HISTORY_LEN = 15
FIX_MEMORY = 50
TRAIL_LEN = 15

# Positive evidence of different families is independent, which matters for
# raising an ALERT without a decisive reading.
FAMILY = {
    "NETWORK_MISMATCH": "network",
    "IMPLAUSIBLE_SPEED": "track",
    "TELEPORT": "track",
    "UNREACHABLE_AFTER_SILENCE": "track",
    "FROZEN_GPS": "frozen",
    "NO_GNSS_FIX": "gnss",
}


@dataclass
class Silence:
    start: datetime
    via_watchdog: bool = False
    outage_seen: bool = False
    outage_cleared_at: datetime | None = None
    # Once a silence is judged as jamming it stays so until the truck is back.
    escalated: list | None = None
    last_check: datetime | None = None


@dataclass
class FleetView:
    """What the other trucks saw recently, to tell a dead zone from jamming."""

    # (timestamp, lat, lon, truck_id) of network-confirmed reports
    confirmed: deque = field(default_factory=deque)
    # (timestamp, lat, lon, truck_id) where trucks went silent
    silences: deque = field(default_factory=deque)

    def note(self, kind: str, ts: datetime, lat: float, lon: float, truck_id: str) -> None:
        events = self.confirmed if kind == "confirmed" else self.silences
        events.append((ts, lat, lon, truck_id))
        while events and ts - events[0][0] > FLEET_MEMORY:
            events.popleft()

    def confirmed_near(self, lat, lon, radius_m, since, exclude) -> tuple | None:
        """The latest network-confirmed report by another truck near (lat, lon)."""
        for event in reversed(self.confirmed):
            ts, elat, elon, truck_id = event
            if ts < since:
                break
            if truck_id != exclude and haversine_m(lat, lon, elat, elon) <= radius_m:
                return event
        return None

    def silent_near(self, lat, lon, radius_m, since, until, exclude) -> set[str]:
        """Other trucks that went silent near (lat, lon) between `since` and `until`."""
        return {
            truck_id
            for ts, elat, elon, truck_id in self.silences
            if truck_id != exclude
            and since <= ts <= until
            and haversine_m(lat, lon, elat, elon) <= radius_m
        }


@dataclass
class TruckState:
    """What the engine remembers about one truck between reports."""

    score: float = 0
    level: str = "NORMAL"
    # (timestamp, lat, lon) of recent reports that carried a GPS fix
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_LEN))
    last_ts: datetime | None = None
    last_seq: int | None = None
    last_fix: NetworkPosition | None = None
    last_fix_key: tuple | None = None
    reports_since_retrieval: int = 0
    # positive points already counted per network fix (see _compare)
    fix_points: OrderedDict = field(default_factory=OrderedDict)
    positive_fixes: set = field(default_factory=set)
    families: set = field(default_factory=set)
    decisive: bool = False
    recent_positive: deque = field(default_factory=lambda: deque(maxlen=6))
    consistent_streak: int = 0
    unverified_streak: int = 0
    identical_streak: int = 0
    # (timestamp, lat, lon) of the last report the network confirmed
    last_trusted: tuple | None = None
    last_trusted_postcode: str | None = None
    last_trusted_suburb: str | None = None
    silence: Silence | None = None
    # mock block of the last report, reused when the watchdog checks a silent truck
    last_mock: dict | None = None
    # SIM identity (from the fleet registry) and the device it should be in
    iccid: str | None = None
    expected_imei: str | None = None
    last_device_check: datetime | None = None
    device_problem: list | None = None
    # the network last said the SIM is reachable (Loss of Connectivity events)
    network_reachable: bool | None = None
    # when a report for this truck was last rejected by check_integrity
    last_rejected: datetime | None = None
    # last network fixes, for the map when the GPS is not trusted
    network_trail: deque = field(default_factory=lambda: deque(maxlen=TRAIL_LEN))
    # Telstra API failures while handling the last report
    api_errors: int = 0


def parse_ts(value: str | datetime) -> datetime:
    ts = telstra.parse_time(value)
    if ts is None:
        raise ValueError(f"invalid timestamp: {value!r}")
    return ts


# --- Layer 0: integrity --------------------------------------------------------


def check_integrity(
    pos: dict,
    state: TruckState,
    expected_phone: str | None,
    now: datetime | None = None,
    signature_ok: bool | None = None,
) -> dict | None:
    """Reject reports that can't come from this truck's tracker.

    Returns a REPORT_INTEGRITY alert, or None if the report can be used.
    `now` turns on the clock check; leave it out for simulated clocks.
    `signature_ok` is None when reports are not signed (no key configured).
    """
    problems = []
    if signature_ok is False:
        problems.append(
            _ev("BAD_SIGNATURE", 0, "the report is not signed with this truck's device key")
        )
    if expected_phone is not None and pos["device_phone"] != expected_phone:
        problems.append(
            _ev(
                "WRONG_SIM",
                0,
                f"sent with SIM {_mask(pos['device_phone'])}, but {pos['truck_id']} "
                f"is registered to {_mask(expected_phone)}",
            )
        )
    ts = parse_ts(pos["timestamp"])
    if state.last_ts is not None and ts < state.last_ts:
        problems.append(
            _ev("REPLAY", 0, f"timestamp {ts:%H:%M:%S} is older than the last report's")
        )
    seq = pos.get("seq")
    if seq is not None and state.last_seq is not None and seq <= state.last_seq:
        problems.append(_ev("REPLAY", 0, f"sequence number {seq} was already used"))
    if now is not None and abs(ts - now) > MAX_CLOCK_SKEW:
        problems.append(_ev("CLOCK_SKEW", 0, f"timestamp is {abs(ts - now)} away from our clock"))
    if not problems:
        return None
    state.last_rejected = ts
    return _alert(pos, "REPORT_INTEGRITY", "high", [], 0, evidence=problems)


def acknowledge(state: TruckState) -> None:
    """An operator has dealt with the incident: start again from NORMAL."""
    state.level = "NORMAL"
    state.score = 0
    state.positive_fixes.clear()
    state.families.clear()
    state.decisive = False
    state.recent_positive.clear()
    state.consistent_streak = 0
    if state.device_problem:
        # The operator confirmed the device change (e.g. a replaced tracker):
        # the next check binds the new IMEI.
        state.device_problem = None
        state.expected_imei = None


# --- Entry point ---------------------------------------------------------------


def evaluate(
    pos: dict,
    repeat_count: int = 0,
    state: TruckState | None = None,
    fleet: FleetView | None = None,
) -> dict | None:
    """Score one report and return the alert it leads to, if any.

    `state` carries the truck's history between calls. Without it the report
    is judged on its own, as if it were the truck's first. `fleet` is what the
    other trucks saw; without it, silences are judged without fleet consensus.
    """
    state = state if state is not None else TruckState()
    state.api_errors = 0
    ts = parse_ts(pos["timestamp"])
    try:
        if not pos["connected"]:
            return _evaluate_silence(pos, ts, state, repeat_count, fleet)
        return _evaluate_report(pos, ts, state, repeat_count, fleet)
    finally:
        state.last_ts = ts
        state.last_mock = pos.get("_mock")
        if pos.get("seq") is not None:
            state.last_seq = pos["seq"]


def evaluate_missing(
    truck_id: str,
    phone: str,
    now: datetime,
    repeat_count: int = 0,
    state: TruckState | None = None,
    fleet: FleetView | None = None,
) -> dict | None:
    """Watchdog: judge a truck that sent nothing at all, not even a silence event.

    The Loss of Connectivity event can come late (3GPP timers default to
    about an hour) or never, so silence is also measured on our side. Returns
    an alert once the truck has been quiet for WATCHDOG_SILENCE, else None.
    """
    if state is None or state.last_ts is None or now - state.last_ts <= WATCHDOG_SILENCE:
        return None
    silence = state.silence
    if silence and silence.last_check and now - silence.last_check < WATCHDOG_EVERY:
        return None
    state.api_errors = 0
    pos = {
        "truck_id": truck_id,
        "device_phone": phone,
        "timestamp": now.isoformat(),
        "connected": False,
        "lat": None,
        "lon": None,
        "postcode": state.last_trusted_postcode,
        "_mock": state.last_mock,
    }
    # The silence started with the last thing we heard. last_ts is left alone,
    # so a late report from the tracker is still accepted.
    return _evaluate_silence(
        pos, now, state, repeat_count, fleet, start=state.last_ts, trigger="watchdog"
    )


def evaluate_disconnect(
    truck_id: str,
    phone: str,
    when: datetime,
    repeat_count: int = 0,
    state: TruckState | None = None,
    fleet: FleetView | None = None,
    mock: dict | None = None,
) -> dict | None:
    """Loss of Connectivity event: the network says the device dropped off at `when`."""
    state = state if state is not None else TruckState()
    state.api_errors = 0
    state.network_reachable = False
    if mock is not None:
        state.last_mock = mock
    pos = {
        "truck_id": truck_id,
        "device_phone": phone,
        "timestamp": when.isoformat(),
        "connected": False,
        "lat": None,
        "lon": None,
        "postcode": state.last_trusted_postcode,
        "_mock": state.last_mock,
    }
    return _evaluate_silence(pos, when, state, repeat_count, fleet, start=when, trigger="event")


def note_reachable(state: TruckState) -> None:
    """The network says the SIM is reachable again. Only real reports end a silence."""
    state.network_reachable = True


# --- Layers 1-2: evidence and score ----------------------------------------------


def _evaluate_report(pos: dict, ts: datetime, state: TruckState, repeat_count: int, fleet=None):
    reconnecting = state.silence is not None
    state.silence = None  # back online
    lat, lon = pos.get("lat"), pos.get("lon")
    # A tracker that says it has no fix may still send its last position: ignore it.
    has_gps = lat is not None and lon is not None and pos.get("fix") is not False

    apis: list[str] = []
    evidence: list[dict] = _device_evidence(pos, ts, state, apis, force=reconnecting)
    if has_gps:
        evidence += _track_evidence(state, ts, lat, lon, reconnecting)
        net_evidence, consistent, new_fix = _network_evidence(pos, ts, state, apis)
        evidence += net_evidence
        evidence += _frozen_evidence(state, lat, lon, new_fix)
    else:
        evidence.append(_ev("NO_GNSS_FIX", 1, "the tracker has no GPS fix"))
        state.identical_streak = 0
        consistent = False
        _follow_on_network(pos, state, apis)

    _update_score(state, evidence, consistent)

    if has_gps:
        state.history.append((ts, lat, lon))
        if consistent:
            state.last_trusted = (ts, lat, lon)
            state.last_trusted_postcode = pos.get("postcode")
            state.last_trusted_suburb = pos.get("suburb")
            if fleet is not None:
                fleet.note("confirmed", ts, lat, lon, pos["truck_id"])

    return _decide(pos, state, evidence, apis, repeat_count)


def _track_evidence(
    state: TruckState, ts: datetime, lat: float, lon: float, reconnecting: bool = False
) -> list[dict]:
    """Speed between this GPS fix and the previous one."""
    if not state.history:
        return []
    prev_ts, prev_lat, prev_lon = state.history[-1]
    dt = (ts - prev_ts).total_seconds()
    if dt <= 0:
        return []
    d = haversine_m(prev_lat, prev_lon, lat, lon)
    kmh = d / dt * 3.6
    moved = f"the GPS moved {d / 1000:.1f} km in {dt / 60:.0f} min ({kmh:.0f} km/h)"
    if d >= TELEPORT_MIN_JUMP_M and kmh >= TELEPORT_SPEED_KMH:
        return [_ev("TELEPORT", DECISIVE_POINTS, moved, decisive=True)]
    if reconnecting and d >= RECONNECT_MIN_JUMP_M and kmh > RECONNECT_SPEED_KMH:
        summary = f"after its silence the truck reappeared too far away: {moved}"
        return [_ev("UNREACHABLE_AFTER_SILENCE", 3, summary)]
    if d >= IMPLAUSIBLE_MIN_JUMP_M and kmh >= IMPLAUSIBLE_SPEED_KMH:
        return [_ev("IMPLAUSIBLE_SPEED", 3, moved)]
    return []


def _frozen_evidence(state: TruckState, lat: float, lon: float, new_fix: bool) -> list[dict]:
    if state.history and state.history[-1][1:] == (lat, lon):
        state.identical_streak += 1
    else:
        state.identical_streak = 1
    if state.identical_streak >= FROZEN_AFTER_REPORTS and new_fix:
        return [
            _ev(
                "FROZEN_GPS",
                1,
                f"the GPS position has not changed for {state.identical_streak} reports "
                "while the network position moved",
            )
        ]
    return []


def _network_evidence(
    pos: dict, ts: datetime, state: TruckState, apis: list[str]
) -> tuple[list[dict], bool, bool]:
    """Compare the GPS fix with the network. Returns (evidence, consistent, new_fix)."""
    phone, mock = pos["device_phone"], pos.get("_mock")
    lat, lon = pos["lat"], pos["lon"]

    # Location Verification as a cheap shortcut. Its TRUE only proves the
    # network area lies inside our circle, so it confirms the GPS to within
    # the network radius only if the circle is at most twice that radius.
    last_r = state.last_fix.radius_m if state.last_fix else None
    radius = VERIFY_MIN_RADIUS_M if last_r is None else max(VERIFY_MIN_RADIUS_M, 2 * last_r)
    tight = last_r is not None and radius <= 2 * last_r
    verdict = telstra.verify_location(phone, lat, lon, radius, mock, FRESH_FIX_S)
    apis.append("Location Verification")
    if isinstance(verdict, NetworkUnavailable):
        _note_unavailable(state, verdict)
    fresh_verdict = (
        isinstance(verdict, VerifyResult)
        and _age_s(ts, verdict.last_location_time) <= VERIFY_SHORTCUT_MAX_AGE_S
    )
    if (
        fresh_verdict
        and verdict.result == "TRUE"
        and tight
        and state.reports_since_retrieval < RETRIEVAL_REFRESH_REPORTS
    ):
        state.reports_since_retrieval += 1
        state.unverified_streak = 0
        summary = (
            f"Location Verification confirms the truck is within {radius / 1000:.1f} km "
            "of its GPS position"
        )
        return [_ev("NETWORK_MATCH", -2, summary)], True, False

    net = telstra.retrieve_location(phone, mock, FRESH_FIX_S)
    apis.append("Location Retrieval")
    if isinstance(net, NetworkPosition):
        age = _age_s(ts, net.last_location_time)
        if age <= MAX_FIX_AGE_S:
            state.unverified_streak = 0
            new_fix = _remember_fix(state, net)
            ev = _compare(state, ts, lat, lon, net)
            return [ev], ev["points"] < 0, new_fix
        reason = f"the network's last fix is {age / 60:.0f} min old"
    else:
        _note_unavailable(state, net)
        reason = _describe(net)

    # No usable Retrieval: fall back on Verification alone.
    if fresh_verdict and verdict.result == "FALSE":
        state.unverified_streak = 0
        summary = (
            f"Location Verification says the truck is not within {radius / 1000:.1f} km "
            f"of its GPS position ({reason})"
        )
        return [_ev("NETWORK_MISMATCH", 3, summary)], False, False
    state.unverified_streak += 1
    return [_ev("NETWORK_UNVERIFIABLE", 0, f"the GPS could not be checked: {reason}")], False, False


def _compare(state: TruckState, ts: datetime, lat: float, lon: float, net: NetworkPosition):
    """Points for the distance between the GPS and a network fix.

    The GPS position compared is the one reported closest to the time of the
    network fix, and the radius grows by how far a truck could have driven in
    the time left between the two.

    A network fix's errors are the same on every report that sees that fix
    (same cell), so its positive points count once: a fix seen again only
    adds what it scores above what it already scored.
    """
    claim_ts, claim_lat, claim_lon = ts, lat, lon
    dt = 0.0
    if net.last_location_time is not None:
        candidates = [*state.history, (ts, lat, lon)]
        claim_ts, claim_lat, claim_lon = min(
            candidates, key=lambda c: abs((c[0] - net.last_location_time).total_seconds())
        )
        dt = abs((claim_ts - net.last_location_time).total_seconds())
    r_eff = net.radius_m + GPS_ERROR_M + MAX_TRUCK_SPEED_MS * dt
    d = haversine_m(claim_lat, claim_lon, net.lat, net.lon)
    q = d / r_eff

    points, decisive = DECISIVE_POINTS, True
    for bound, band_points in MISMATCH_BANDS:
        if q <= bound:
            points, decisive = band_points, False
            break

    key = _fix_key(net)
    already = state.fix_points.get(key, 0)
    contributed = points if points <= 0 else max(0, points - already)
    state.fix_points[key] = max(already, points, 0)
    state.fix_points.move_to_end(key)
    while len(state.fix_points) > FIX_MEMORY:
        state.fix_points.popitem(last=False)
    if points > 0:
        state.positive_fixes.add(key)

    summary = (
        f"the network places the truck {d / 1000:.1f} km from its GPS position, "
        f"where up to {r_eff / 1000:.1f} km would be normal"
    )
    if contributed != points:
        summary += " (same network fix as before, counted once)"
    return _ev(
        "NETWORK_MATCH" if points < 0 else "NETWORK_MISMATCH", contributed, summary, decisive
    )


def _fix_key(net: NetworkPosition) -> tuple:
    return (round(net.lat, 4), round(net.lon, 4), round(net.radius_m))


def _remember_fix(state: TruckState, net: NetworkPosition) -> bool:
    """Keep the fix for the map and the next radius. True if it is a new one."""
    key = _fix_key(net)
    new_fix = key != state.last_fix_key
    state.last_fix, state.last_fix_key = net, key
    state.reports_since_retrieval = 0
    if new_fix:
        state.network_trail.append((round(net.lat, 5), round(net.lon, 5)))
    return new_fix


def _follow_on_network(pos: dict, state: TruckState, apis: list[str]) -> None:
    """No GPS to check: still locate the truck so the map can follow it."""
    net = telstra.retrieve_location(pos["device_phone"], pos.get("_mock"), FRESH_FIX_S)
    apis.append("Location Retrieval")
    if isinstance(net, NetworkPosition):
        _remember_fix(state, net)
    else:
        _note_unavailable(state, net)


def _update_score(state: TruckState, evidence: list[dict], consistent: bool) -> None:
    total = sum(e["points"] for e in evidence)
    state.score = min(MAX_SCORE, max(0, state.score + total))
    positive = [e for e in evidence if e["points"] > 0]
    for e in positive:
        state.families.add(FAMILY.get(e["kind"], e["kind"]))
        state.decisive = state.decisive or e.get("decisive", False)
        state.recent_positive.append(e)
    if positive:
        state.consistent_streak = 0
    elif consistent:
        state.consistent_streak += 1
    if state.score == 0:
        state.positive_fixes.clear()
        state.families.clear()
        state.decisive = False

    if state.level == "ALERT":
        return  # only an operator clears an alert
    corroborated = state.decisive or len(state.positive_fixes) >= 2 or len(state.families) >= 2
    if state.score >= ALERT_SCORE and corroborated:
        state.level = "ALERT"
    elif state.score >= WATCH_SCORE:
        state.level = "WATCH"
    elif (
        state.level == "WATCH"
        and state.score == 0
        and state.consistent_streak >= LEAVE_WATCH_AFTER_CONSISTENT
    ):
        state.level = "NORMAL"


def _decide(pos: dict, state: TruckState, evidence: list[dict], apis: list[str], repeat_count):
    if state.device_problem:
        shown = _merge_evidence(state.device_problem, evidence)
        return _alert(pos, "DEVICE_TAMPERING", "high", apis, repeat_count, state, shown)
    if state.level == "ALERT":
        shown = _merge_evidence(state.recent_positive, evidence)
        strength = int(min(10, max(0, state.score - ALERT_SCORE)))
        return _alert(pos, "GPS_SPOOFING", "high", apis, repeat_count, state, shown, strength)
    if state.unverified_streak >= UNVERIFIABLE_AFTER_REPORTS:
        return _alert(pos, "LOCATION_UNVERIFIABLE", "medium", apis, repeat_count, state, evidence)
    if state.level == "WATCH":
        shown = _merge_evidence(state.recent_positive, evidence)
        return _alert(pos, "LOCATION_UNCERTAIN", "medium", apis, repeat_count, state, shown)
    return None


def _merge_evidence(past, current: list[dict]) -> list[dict]:
    merged = list(past)
    merged += [e for e in current if e not in merged]
    return merged


# --- Layer 3: silences ---------------------------------------------------------


def _evaluate_silence(
    pos: dict,
    ts: datetime,
    state: TruckState,
    repeat_count: int,
    fleet: FleetView | None = None,
    start: datetime | None = None,
    trigger: str = "report",
):
    """`trigger`: a `connected: false` report, a Loss of Connectivity event, or the watchdog."""
    mock = pos.get("_mock")
    truck_id = pos["truck_id"]
    new_silence = state.silence is None
    if new_silence:
        state.silence = Silence(start=start or ts, via_watchdog=trigger == "watchdog")
    silence = state.silence
    silence.last_check = ts
    silent_min = (ts - silence.start).total_seconds() / 60
    if trigger == "watchdog":
        apis = ["Network Availability"]
        summary = f"no report for {silent_min:.0f} min and no Loss of Connectivity event"
        if state.network_reachable:
            summary += ", although the network last said the SIM is reachable"
        evidence = [_ev("NO_REPORTS", 0, summary)]
    elif trigger == "event":
        apis = ["Loss of Connectivity", "Network Availability"]
        evidence = [
            _ev(
                "LOSS_OF_CONNECTIVITY",
                0,
                f"Telstra reported the device disconnected at {silence.start:%H:%M} UTC",
            )
        ]
    else:
        apis = ["Loss of Connectivity", "Network Availability"]
        evidence = []

    # Someone may have deactivated the SIM or moved it to another device.
    _device_evidence(pos, ts, state, apis, force=new_silence)
    if new_silence and fleet is not None and _healthy_before(state, silence.start):
        place = _recent_trusted(state, silence.start)
        if place is not None:
            fleet.note("silence", silence.start, place[0], place[1], truck_id)
    if state.device_problem:
        shown = _merge_evidence(state.device_problem, evidence)
        return _alert(pos, "DEVICE_TAMPERING", "high", apis, repeat_count, evidence=shown)

    if silence.escalated is not None:
        return _jamming(pos, state, apis, silence.escalated, repeat_count)

    # The area comes from the last report the network confirmed, not from the
    # tracker's own claim (and a jammed tracker can't send one anyway).
    postcode = state.last_trusted_postcode or pos.get("postcode")
    suburb = state.last_trusted_suburb or pos.get("suburb")
    found = telstra.outages(postcode, mock, suburb)
    if isinstance(found, NetworkUnavailable):
        _note_unavailable(state, found)
        evidence.append(
            _ev("OUTAGE_LOOKUP_FAILED", 0, f"outages could not be checked: {_describe(found)}")
        )
        found = []
    place = _recent_trusted(state, silence.start)
    covering = [
        o
        for o in found
        if (o.start is None or o.start <= silence.start + OUTAGE_START_TOLERANCE)
        and _outage_affects_tracker(o, place)
    ]

    if covering:
        silence.outage_seen, silence.outage_cleared_at = True, None
        ends = [o.end for o in covering]
        end = None if None in ends else max(ends)
        if end is not None and ts > end + OUTAGE_GRACE:
            evidence.append(
                _ev(
                    "SILENCE_PAST_OUTAGE",
                    0,
                    f"the Telstra outage ended at {end:%H:%M} UTC and the tracker is still silent",
                )
            )
            return _escalate(pos, state, apis, evidence, repeat_count)
        until = f" until {end:%H:%M} UTC" if end else ""
        evidence.append(_ev("KNOWN_OUTAGE", 0, f"Telstra reports an outage in this area{until}"))
        return _alert(pos, "KNOWN_OUTAGE", "info", apis, repeat_count, evidence=evidence)

    if silence.outage_seen:
        silence.outage_cleared_at = silence.outage_cleared_at or ts
        if ts - silence.outage_cleared_at > OUTAGE_GRACE:
            evidence.append(
                _ev(
                    "SILENCE_PAST_OUTAGE",
                    0,
                    f"the Telstra outage cleared at {silence.outage_cleared_at:%H:%M} UTC "
                    "and the tracker is still silent",
                )
            )
            return _escalate(pos, state, apis, evidence, repeat_count)
        evidence.append(
            _ev("KNOWN_OUTAGE", 0, "the Telstra outage has just cleared, waiting for a reconnect")
        )
        return _alert(pos, "KNOWN_OUTAGE", "info", apis, repeat_count, evidence=evidence)

    gap = coverage.gap_near(*place) if place else None
    if gap is not None:
        other = None
        if fleet is not None:
            since = silence.start - GAP_CONTRADICTED_WITHIN
            other = fleet.confirmed_near(gap.lat, gap.lon, gap.core_radius_m, since, truck_id)
        if other is not None:
            ago = (silence.start - other[0]).total_seconds() / 60
            evidence.append(
                _ev(
                    "GAP_HAS_SIGNAL",
                    0,
                    f"{other[3]} had signal inside {gap.name} {max(ago, 0):.0f} min before",
                )
            )
            return _escalate(pos, state, apis, evidence, repeat_count)
        deadline_min = gap.crossing_p95_min * GAP_DEADLINE_FACTOR
        if silent_min > deadline_min:
            evidence.append(
                _ev(
                    "SILENCE_PAST_GAP",
                    0,
                    f"silent for {silent_min:.0f} min in {gap.name}, which trucks usually "
                    f"cross in {gap.crossing_p95_min:.0f} min",
                )
            )
            return _escalate(pos, state, apis, evidence, repeat_count)
        evidence.append(
            _ev(
                "COVERAGE_GAP",
                0,
                f"last confirmed position is in {gap.name}; trucks usually cross it in "
                f"{gap.crossing_p95_min:.0f} min, so the alert waits {deadline_min:.0f} min",
            )
        )
        return _alert(pos, "COVERAGE_GAP", "info", apis, repeat_count, evidence=evidence)

    others = set()
    if fleet is not None and place is not None:
        others = fleet.silent_near(
            place[0],
            place[1],
            FLEET_SILENCE_RADIUS_M,
            silence.start - FLEET_SILENCE_WINDOW,
            silence.start + FLEET_SILENCE_WINDOW,
            truck_id,
        )
    if len(others) >= FLEET_SILENCE_MIN_OTHERS:
        names = ", ".join(sorted(others))
        if silent_min > UNMAPPED_GAP_DEADLINE_MIN:
            evidence.append(
                _ev(
                    "SILENCE_PAST_GAP",
                    0,
                    f"silent for {silent_min:.0f} min where {names} also lost signal",
                )
            )
            return _escalate(pos, state, apis, evidence, repeat_count)
        evidence.append(
            _ev(
                "FLEET_DEAD_ZONE",
                0,
                f"{names} also lost signal within {FLEET_SILENCE_RADIUS_M // 1000} km in the "
                f"same {FLEET_SILENCE_WINDOW.seconds // 60} min, probably a dead zone not on the "
                f"map yet; the alert waits {UNMAPPED_GAP_DEADLINE_MIN} min",
            )
        )
        return _alert(pos, "COVERAGE_GAP", "info", apis, repeat_count, evidence=evidence)

    evidence.append(_ev("UNEXPLAINED_SILENCE", 0, "no known outage or coverage gap explains it"))
    return _escalate(pos, state, apis, evidence, repeat_count)


def _device_evidence(
    pos: dict, ts: datetime, state: TruckState, apis: list[str], force: bool = False
) -> list[dict]:
    """Check with Control Center that the SIM is still active and in the same device.

    Runs every DEVICE_CHECK_EVERY, or at once with `force` (a silence starts, the
    tracker comes back). The first IMEI seen is taken as the truck's device.
    """
    due = (
        force
        or state.last_device_check is None
        or ts - state.last_device_check >= DEVICE_CHECK_EVERY
    )
    if not due:
        return []
    details = telstra.device_details(state.iccid, pos.get("_mock"))
    if isinstance(details, NetworkUnavailable):
        _note_unavailable(state, details)
        return []
    state.last_device_check = ts
    apis.append("Control Center")
    problems = []
    if details.imei:
        if state.expected_imei is None:
            state.expected_imei = details.imei
        elif details.imei != state.expected_imei:
            problems.append(
                _ev(
                    "IMEI_CHANGED",
                    0,
                    f"the truck's SIM is now in another device (IMEI ending "
                    f"{details.imei[-4:]} instead of {state.expected_imei[-4:]})",
                )
            )
    if details.status and details.status not in ACTIVE_SIM_STATUSES:
        problems.append(
            _ev("SIM_NOT_ACTIVE", 0, f"Control Center reports the SIM as {details.status}")
        )
    if problems:
        state.device_problem = problems
    return problems


def _outage_affects_tracker(outage, place: tuple[float, float] | None) -> bool:
    """Does this outage explain the tracker's silence? Right technology, right place."""
    if outage.technology and outage.technology.upper() not in TRACKER_TECHNOLOGIES:
        return False
    if outage.area and place is not None:
        return telstra.area_contains(outage.area, place[0], place[1], OUTAGE_AREA_MARGIN_M)
    return True


def _healthy_before(state: TruckState, when: datetime) -> bool:
    """Did the truck look fine before going silent? Only then is its silence
    evidence of a dead zone for the other trucks."""
    if state.level != "NORMAL" or state.device_problem:
        return False
    return state.last_rejected is None or when - state.last_rejected > HEALTHY_SINCE_REJECTION


def _recent_trusted(state: TruckState, silence_start: datetime) -> tuple[float, float] | None:
    """The last network-confirmed position, if recent enough to place a silent truck."""
    if state.last_trusted is None:
        return None
    trusted_ts, lat, lon = state.last_trusted
    if silence_start - trusted_ts > TRUSTED_POSITION_MAX_AGE:
        return None
    return lat, lon


def _escalate(pos: dict, state: TruckState, apis: list[str], evidence: list[dict], repeat_count):
    state.silence.escalated = [e for e in evidence if e["kind"] != "NO_REPORTS"]
    return _jamming(pos, state, apis, evidence, repeat_count)


def _jamming(pos: dict, state: TruckState, apis: list[str], evidence: list[dict], repeat_count):
    # Any age: we want the last place the network saw the device.
    net = telstra.retrieve_location(pos["device_phone"], pos.get("_mock"), None)
    apis = [*apis, "Location Retrieval"]
    network = net if isinstance(net, NetworkPosition) else state.last_fix
    if isinstance(net, NetworkUnavailable):
        _note_unavailable(state, net)
    return _alert(
        pos, "JAMMING_SUSPECTED", "high", apis, repeat_count, evidence=evidence, network=network
    )


# --- Helpers -------------------------------------------------------------------


def _ev(kind: str, points: float, summary: str, decisive: bool = False) -> dict:
    e = {"kind": kind, "points": points, "summary": summary}
    if decisive:
        e["decisive"] = True
    return e


def _age_s(ts: datetime, when: datetime | None) -> float:
    """Age of a network fix at report time. Unknown time counts as fresh."""
    if when is None:
        return 0.0
    return max(0.0, (ts - when).total_seconds())


def _note_unavailable(state: TruckState, failure: NetworkUnavailable) -> None:
    if failure.is_api_error:
        state.api_errors += 1


def _describe(failure: NetworkUnavailable) -> str:
    return {
        "UNABLE_TO_LOCATE": "the network cannot locate the SIM",
        "UNKNOWN_RESULT": "the network answered UNKNOWN",
        "NO_MOCK_DATA": "no network data",
        "NO_AREA": "the truck's area is unknown",
    }.get(failure.reason, f"Telstra API error ({failure.reason})")


def _mask(phone: str) -> str:
    return phone[:4] + "…" + phone[-3:] if len(phone) > 7 else "…"


def _alert(
    pos: dict,
    alert_type: str,
    severity: str,
    apis: list[str],
    repeat_count: int,
    state: TruckState | None = None,
    evidence: list[dict] | None = None,
    strength: int = 0,
    network: NetworkPosition | None = None,
) -> dict:
    network = network or (state.last_fix if state else None)
    gap_km = None
    if network and pos.get("lat") is not None and pos.get("lon") is not None:
        gap_km = haversine_m(pos["lat"], pos["lon"], network.lat, network.lon) / 1000
    evidence = [
        {"kind": e["kind"], "points": e["points"], "summary": e["summary"]}
        for e in (evidence or [])
    ]

    return {
        "truck_id": pos["truck_id"],
        "timestamp": pos["timestamp"],
        "type": alert_type,
        "severity": severity,
        "risk_score": agent.score(alert_type, repeat_count, strength),
        "explanation": agent.explain(
            alert_type,
            pos["truck_id"],
            gap_km,
            radius_km=network.radius_m / 1000 if network else None,
            evidence=evidence,
        ),
        "reported_position": {"lat": pos["lat"], "lon": pos["lon"]}
        if pos.get("lat") is not None
        else None,
        "network_position": (
            {
                "lat": network.lat,
                "lon": network.lon,
                "radius_m": network.radius_m,
                "last_location_time": network.last_location_time.isoformat()
                if network.last_location_time
                else None,
            }
            if network
            else None
        ),
        "apis_used": apis,
        "evidence": evidence,
        "actions": dispatch.actions_for(alert_type),
    }
