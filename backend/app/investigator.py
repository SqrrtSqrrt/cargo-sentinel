"""The agentic step: an investigator that looks into medium and high alerts.

The rules decide fast, on fixed thresholds. Many alerts stay ambiguous
("location uncertain", a silence near a dead zone), and until now the
dispatcher had to dig. The investigator digs by itself: it gathers more
evidence with the tools below (a fresh network fix, outages around where the
network sees the truck, the SIM's device, the trucks nearby), gives a verdict
(escalate, watch, likely benign), and leaves a record of every step.

Two engines, same tools, same report:
- "llm": Claude Haiku 5.5 chooses which tools to call (needs ANTHROPIC_API_KEY);
- "playbook": a fixed sequence, so the demo and the tests work offline.

Guardrails live in code, not in the prompt:
- only the tools listed here, at most MAX_TOOL_CALLS per investigation;
- it can raise a medium alert to high, never lower or close an alert (an
  operator acknowledges);
- it notifies the dispatcher at most once;
- it never blocks the ingestion of reports.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import rules
from . import telstra_client as telstra
from .config import settings

log = logging.getLogger("cargo-sentinel.investigator")

MODEL = settings.anthropic_model  # claude-haiku-5-5 by default: fast, small tasks
MAX_TOOL_CALLS = 8
MAX_TURNS = 6
# The playbook raises a medium alert to high only beyond what honest trucks
# ever reach on a network fix (q ~3 in the simulator's noisy model).
PLAYBOOK_ESCALATE_Q = 4.0
VERDICTS = ("escalate", "watch", "likely_benign")


@dataclass
class Investigation:
    alert_id: int
    truck_id: str
    alert_type: str
    engine: str
    status: str = "running"  # running, done, failed
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None
    steps: list[dict] = field(default_factory=list)
    verdict: str | None = None
    confidence: float | None = None
    summary: str = ""
    recommended_actions: list[str] = field(default_factory=list)
    notified: bool = False
    escalated: bool = False
    error: str | None = None

    def public(self) -> dict:
        """The part shown on the alert (contracts/alert.schema.json `investigation`)."""
        return {
            "status": self.status,
            "engine": self.engine,
            "verdict": self.verdict,
            "confidence": self.confidence,
            "summary": self.summary,
            "recommended_actions": self.recommended_actions,
            "escalated": self.escalated,
            "steps": [{"tool": s["tool"], "outcome": s["outcome"]} for s in self.steps],
        }


@dataclass
class ToolContext:
    """What the tools may touch. Provided by main.py, which owns the state."""

    alert: dict
    state: rules.TruckState
    phone: str
    lock: Any  # main's RLock: every read or write of shared state goes through it
    nearby: Callable[[float, float, float], list[dict]]
    fleet_health: Callable[[], dict]
    notify: Callable[[dict, str, bool], None]
    escalate: Callable[[dict, str], None]


# --- Tools ---------------------------------------------------------------------


def _claim(ctx: ToolContext) -> tuple | None:
    with ctx.lock:
        return ctx.state.history[-1] if ctx.state.history else None


def tool_truck_context(ctx: ToolContext, _args: dict) -> dict:
    with ctx.lock:
        s = ctx.state
        fix = s.last_fix
        return {
            "alert": {k: ctx.alert.get(k) for k in ("type", "severity", "timestamp")},
            "evidence": [e["summary"] for e in ctx.alert.get("evidence", [])][:6],
            "level": s.level,
            "score": s.score,
            "last_gps": [
                {"time": t.isoformat(), "lat": lat, "lon": lon}
                for t, lat, lon in list(s.history)[-3:]
            ],
            "last_network_fix": (
                {"lat": fix.lat, "lon": fix.lon, "radius_m": fix.radius_m} if fix else None
            ),
            "silent_since": s.silence.start.isoformat() if s.silence else None,
            "area": {"postcode": s.last_trusted_postcode, "suburb": s.last_trusted_suburb},
        }


def _now(ctx: ToolContext) -> datetime:
    """The time the investigation runs at: the latest report or alert (simulated clocks)."""
    with ctx.lock:
        times = [rules.parse_ts(ctx.alert["timestamp"])]
        if ctx.state.last_ts:
            times.append(ctx.state.last_ts)
    return max(times)


def tool_locate_now(ctx: ToolContext, _args: dict) -> dict:
    """A fresh network fix (maxAge 0), compared with the last GPS claim."""
    with ctx.lock:
        mock = ctx.state.last_mock
    fix = telstra.retrieve_location(ctx.phone, mock, max_age_s=0)
    if isinstance(fix, telstra.NetworkUnavailable):
        return {"located": False, "reason": fix.reason}
    out = {"located": True, "lat": fix.lat, "lon": fix.lon, "radius_m": fix.radius_m}
    if fix.last_location_time is not None:
        age = (_now(ctx) - fix.last_location_time).total_seconds()
        out["age_min"] = round(max(age, 0) / 60, 1)
        out["fresh"] = age <= rules.MAX_FIX_AGE_S
        if not out["fresh"]:
            return out  # an old fix says nothing about where the truck is now
    claim = _claim(ctx)
    if claim:
        d = telstra.haversine_m(claim[1], claim[2], fix.lat, fix.lon)
        out["km_from_gps"] = round(d / 1000, 2)
        out["ratio_to_radius"] = round(d / (fix.radius_m + rules.GPS_ERROR_M), 2)
    return out


def tool_verify_position(ctx: ToolContext, args: dict) -> dict:
    with ctx.lock:
        mock = ctx.state.last_mock
    radius = max(int(args.get("radius_m", rules.VERIFY_MIN_RADIUS_M)), rules.VERIFY_MIN_RADIUS_M)
    result = telstra.verify_location(ctx.phone, args["lat"], args["lon"], radius, mock, 0)
    if isinstance(result, telstra.NetworkUnavailable):
        return {"answered": False, "reason": result.reason}
    return {"answered": True, "result": result.result, "match_rate": result.match_rate}


def tool_check_outages(ctx: ToolContext, _args: dict) -> dict:
    with ctx.lock:
        s = ctx.state
        postcode, suburb, mock = s.last_trusted_postcode, s.last_trusted_suburb, s.last_mock
        place = rules._recent_trusted(s, s.silence.start) if s.silence else None
    found = telstra.outages(postcode, mock, suburb)
    if isinstance(found, telstra.NetworkUnavailable):
        return {"checked": False, "reason": found.reason}
    return {
        "checked": True,
        "outages": [
            {
                "technology": o.technology,
                "until": o.end.isoformat() if o.end else None,
                "affects_tracker": rules._outage_affects_tracker(o, place),
            }
            for o in found
        ],
    }


def tool_check_device(ctx: ToolContext, _args: dict) -> dict:
    with ctx.lock:
        s = ctx.state
        iccid, mock, expected = s.iccid, s.last_mock, s.expected_imei
    details = telstra.device_details(iccid, mock)
    if isinstance(details, telstra.NetworkUnavailable):
        return {"checked": False, "reason": details.reason}
    return {
        "checked": True,
        "sim_status": details.status,
        "same_device": None if not (expected and details.imei) else details.imei == expected,
    }


def tool_fleet_network_health(ctx: ToolContext, _args: dict) -> dict:
    """Is the network locating the other trucks? Tells a platform problem from this SIM."""
    with ctx.lock:
        return ctx.fleet_health()


def tool_nearby_trucks(ctx: ToolContext, args: dict) -> dict:
    with ctx.lock:
        s = ctx.state
        point = s.last_fix and (s.last_fix.lat, s.last_fix.lon)
        point = point or (s.last_trusted and s.last_trusted[1:])
    if not point:
        return {"trucks": [], "reason": "no known position"}
    radius = min(float(args.get("radius_km", 10)), 50.0)
    with ctx.lock:
        return {"trucks": ctx.nearby(point[0], point[1], radius)}


def tool_notify_dispatcher(ctx: ToolContext, args: dict, inv: Investigation) -> dict:
    if inv.notified:
        return {"sent": False, "reason": "the dispatcher was already notified"}
    ctx.notify(ctx.alert, str(args.get("message", ""))[:600], args.get("priority") == "urgent")
    inv.notified = True
    return {"sent": True}


def tool_escalate(ctx: ToolContext, args: dict, inv: Investigation) -> dict:
    with ctx.lock:
        severity = ctx.alert["severity"]
    if severity == "high":
        return {"escalated": False, "reason": "the alert is already high"}
    if severity != "medium":
        return {"escalated": False, "reason": "only medium alerts can be escalated"}
    ctx.escalate(ctx.alert, str(args.get("reason", ""))[:300])
    inv.escalated = inv.notified = True  # escalating notifies the dispatcher
    return {"escalated": True}


def tool_finish(ctx: ToolContext, args: dict, inv: Investigation) -> dict:
    verdict = args.get("verdict")
    if verdict not in VERDICTS:
        return {"error": f"verdict must be one of {VERDICTS}"}
    inv.verdict = verdict
    inv.confidence = max(0.0, min(1.0, float(args.get("confidence", 0.5))))
    inv.summary = str(args.get("summary", ""))[:600]
    inv.recommended_actions = [str(a)[:200] for a in args.get("recommended_actions", [])][:4]
    return {"recorded": True}


READ_TOOLS = {
    "get_truck_context": tool_truck_context,
    "locate_now": tool_locate_now,
    "verify_position": tool_verify_position,
    "check_outages": tool_check_outages,
    "check_device": tool_check_device,
    "nearby_trucks": tool_nearby_trucks,
    "fleet_network_health": tool_fleet_network_health,
}
ACT_TOOLS = {
    "notify_dispatcher": tool_notify_dispatcher,
    "escalate_alert": tool_escalate,
    "finish": tool_finish,
}


def call_tool(ctx: ToolContext, inv: Investigation, name: str, args: dict) -> tuple[dict, bool]:
    """Run one tool under the guardrails. Returns (result, is_error)."""
    if len(inv.steps) >= MAX_TOOL_CALLS and name != "finish":
        return {"error": f"tool budget of {MAX_TOOL_CALLS} calls used: call finish now"}, True
    try:
        if name in READ_TOOLS:
            result = READ_TOOLS[name](ctx, args or {})
        elif name in ACT_TOOLS:
            result = ACT_TOOLS[name](ctx, args or {}, inv)
        else:
            return {"error": f"unknown tool {name}"}, True
    except (KeyError, TypeError, ValueError):
        # Never echo exception text: it would reach API clients through the steps.
        log.warning("investigator tool %s got bad input", name, exc_info=True)
        result = {"error": "bad input for this tool, check its schema"}
    is_error = "error" in result
    inv.steps.append({"tool": name, "input": args, "outcome": _outcome(name, result)})
    return result, is_error


def _outcome(name: str, result: dict) -> str:
    """One line for the dashboard."""
    if "error" in result:
        return f"error: {result['error']}"
    if name == "locate_now":
        if not result.get("located"):
            return f"network can't locate the SIM ({result.get('reason')})"
        if result.get("fresh") is False:
            return f"the network's last fix is {result['age_min']} min old"
        gap = f", {result['km_from_gps']} km from the GPS" if "km_from_gps" in result else ""
        return f"fresh network fix ±{result['radius_m'] / 1000:.1f} km{gap}"
    if name == "check_outages":
        if not result.get("checked"):
            return f"outages not checked ({result.get('reason')})"
        hits = [o for o in result["outages"] if o["affects_tracker"]]
        return f"{len(hits)} outage(s) affecting the tracker" if hits else "no outage explains it"
    if name == "check_device":
        if not result.get("checked"):
            return f"device not checked ({result.get('reason')})"
        same = result["same_device"]
        device = "same device" if same else "DEVICE CHANGED" if same is False else "device unknown"
        return f"SIM {result['sim_status']}, {device}"
    if name == "nearby_trucks":
        silent = [t for t in result["trucks"] if not t.get("connected", True)]
        return f"{len(result['trucks'])} truck(s) nearby, {len(silent)} silent"
    if name == "fleet_network_health":
        return (
            f"{result['confirmed_last_5_min']} of {result['other_trucks']} other trucks "
            "confirmed by the network in the last 5 min"
        )
    if name == "verify_position":
        return f"verification: {result.get('result') or result.get('reason')}"
    if name == "get_truck_context":
        return f"level {result['level']}, score {result['score']}"
    if name == "escalate_alert":
        return "alert raised to high" if result.get("escalated") else result.get("reason", "")
    if name == "notify_dispatcher":
        return "dispatcher notified" if result.get("sent") else result.get("reason", "")
    return "recorded"


# --- Playbook engine (offline) ----------------------------------------------------

SILENCES = {"JAMMING_SUSPECTED", "COVERAGE_GAP", "KNOWN_OUTAGE"}


def run_playbook(ctx: ToolContext, inv: Investigation) -> None:
    """A fixed sequence of checks: what a careful dispatcher would do first."""
    call_tool(ctx, inv, "get_truck_context", {})
    alert_type = ctx.alert["type"]
    device, _ = call_tool(ctx, inv, "check_device", {})
    tampered = device.get("checked") and (
        device.get("same_device") is False
        or device.get("sim_status") not in (None, *rules.ACTIVE_SIM_STATUSES)
    )

    if alert_type in SILENCES:
        outages, _ = call_tool(ctx, inv, "check_outages", {})
        nearby, _ = call_tool(ctx, inv, "nearby_trucks", {"radius_km": 10})
        located, _ = call_tool(ctx, inv, "locate_now", {})
        explained = any(o["affects_tracker"] for o in outages.get("outages", []))
        others_silent = [t for t in nearby.get("trucks", []) if not t.get("connected", True)]
        if tampered:
            _finish(
                ctx, inv, "escalate", 0.9, "The SIM was moved or switched off during the silence."
            )
        elif explained:
            _finish(
                ctx,
                inv,
                "watch",
                0.6,
                "A Telstra outage covers the truck's last confirmed position.",
            )
        elif len(others_silent) >= 2:
            _finish(
                ctx,
                inv,
                "likely_benign",
                0.5,
                f"{len(others_silent)} nearby trucks are silent too: probably a dead zone.",
            )
        else:
            where = (
                "its last network position is on the map"
                if located.get("located")
                else ("the network can't locate it now")
            )
            _finish(ctx, inv, "escalate", 0.8, f"Nothing explains the silence; {where}.")
        return

    located, _ = call_tool(ctx, inv, "locate_now", {})
    q = located.get("ratio_to_radius")
    medium = ctx.alert["severity"] == "medium"
    if alert_type == "REPORT_INTEGRITY":
        if located.get("located") and located.get("fresh", True):
            where = f"the network places the real SIM within ±{located['radius_m'] / 1000:.1f} km"
        else:
            where = "the network can't locate the real SIM now"
        summary = f"Reports for this truck are forged or replayed: trust only the network; {where}."
        _finish(ctx, inv, "escalate", 0.8, summary)
    elif tampered:
        if medium:
            call_tool(ctx, inv, "escalate_alert", {"reason": "SIM moved or deactivated"})
        _finish(
            ctx, inv, "escalate", 0.9, "The tracker's SIM is no longer in its device or active."
        )
    elif q is not None and q > PLAYBOOK_ESCALATE_Q:
        if medium:
            call_tool(ctx, inv, "escalate_alert", {"reason": f"fresh fix {q}x the radius away"})
        summary = f"A fresh network fix puts the truck {located['km_from_gps']} km from its GPS."
        _finish(ctx, inv, "escalate", 0.85, summary)
    elif q is not None and q <= 1:
        verdict = "likely_benign" if medium else "watch"
        _finish(ctx, inv, verdict, 0.6, "A fresh network fix agrees with the GPS right now.")
    elif not located.get("located") or located.get("fresh") is False:
        health, _ = call_tool(ctx, inv, "fleet_network_health", {})
        if health.get("confirmed_last_5_min", 0) >= 1:
            if medium:
                call_tool(ctx, inv, "escalate_alert", {"reason": "only this SIM can't be located"})
            summary = (
                "The network locates the other trucks but not this SIM, while its reports keep "
                "coming: they may be forged, or the tracker was switched off."
            )
            _finish(ctx, inv, "escalate", 0.7, summary)
        else:
            summary = (
                "The network can't locate this SIM now, nor confirm other trucks: possibly a "
                "location platform problem."
            )
            _finish(ctx, inv, "watch", 0.4, summary)
    elif not medium:
        km = located.get("km_from_gps")
        summary = f"A fresh network fix is {km} km from the GPS: it confirms the alert."
        _finish(ctx, inv, "escalate", 0.75, summary)
    else:
        summary = (
            f"A fresh network fix is {located.get('km_from_gps')} km from the GPS: keep watching."
        )
        _finish(ctx, inv, "watch", 0.6, summary)


def _finish(ctx, inv, verdict, confidence, summary) -> None:
    actions = {
        "escalate": ["Call the driver on another channel.", "Follow the network position."],
        "watch": ["No call yet: the next network fixes are checked automatically."],
        "likely_benign": ["No action needed; acknowledge if the next fixes agree."],
    }[verdict]
    call_tool(
        ctx,
        inv,
        "finish",
        {
            "verdict": verdict,
            "confidence": confidence,
            "summary": summary,
            "recommended_actions": actions,
        },
    )


# --- LLM engine (Claude Haiku 5.5) --------------------------------------------------

SYSTEM_PROMPT = """You investigate one alert for a truck fleet's anti-theft system.
A truck's tracker reports its GPS position over a Telstra SIM. Thieves spoof or jam
the GPS, jam the radio, or move the SIM; the Telstra network's own view of the SIM
(location, connectivity, outages) can't be faked by the tracker.

Use the tools to check what the alert needs, then call finish with your verdict:
- escalate: theft or tampering is likely, someone should act now;
- watch: unclear, the next checks may settle it;
- likely_benign: an innocent explanation is supported by evidence.

You can't lower or close an alert; an operator does that. Use escalate_alert only
for a medium alert when the evidence shows theft or tampering is likely. Notify the
dispatcher only when they should act now and don't know it yet. You have at most
8 tool calls. The summary is two sentences a dispatcher can act on."""

_EMPTY = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def _schema(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


TOOL_SCHEMAS = [
    {
        "name": "get_truck_context",
        "description": "The alert's evidence; the truck's recent GPS, network fix, silence, area.",
        "input_schema": _EMPTY,
    },
    {
        "name": "locate_now",
        "description": "A fresh network position of the SIM, compared with the GPS.",
        "input_schema": _EMPTY,
    },
    {
        "name": "verify_position",
        "description": "Is the SIM within radius_m (min 2000) of a point, per the network?",
        "input_schema": _schema(
            {
                "lat": {"type": "number"},
                "lon": {"type": "number"},
                "radius_m": {"type": "integer"},
            },
            ["lat", "lon", "radius_m"],
        ),
    },
    {
        "name": "check_outages",
        "description": "Telstra outages now around the truck's last confirmed position.",
        "input_schema": _EMPTY,
    },
    {
        "name": "check_device",
        "description": "Whether the SIM is still active and in the truck's tracker (IMEI).",
        "input_schema": _EMPTY,
    },
    {
        "name": "nearby_trucks",
        "description": "Fleet trucks near this truck, and whether they are silent.",
        "input_schema": _schema({"radius_km": {"type": "number"}}, ["radius_km"]),
    },
    {
        "name": "fleet_network_health",
        "description": "How many other trucks the network confirmed in the last 5 minutes.",
        "input_schema": _EMPTY,
    },
    {
        "name": "notify_dispatcher",
        "description": "Push a short message to the dispatcher. At most once.",
        "input_schema": _schema(
            {
                "message": {"type": "string"},
                "priority": {"type": "string", "enum": ["normal", "urgent"]},
            },
            ["message", "priority"],
        ),
    },
    {
        "name": "escalate_alert",
        "description": "Raise a medium alert to high. Only when theft or tampering is likely.",
        "input_schema": _schema({"reason": {"type": "string"}}, ["reason"]),
    },
    {
        "name": "finish",
        "description": "Record the verdict. Always the last call.",
        "input_schema": _schema(
            {
                "verdict": {"type": "string", "enum": list(VERDICTS)},
                "confidence": {"type": "number"},
                "summary": {"type": "string"},
                "recommended_actions": {"type": "array", "items": {"type": "string"}},
            },
            ["verdict", "confidence", "summary", "recommended_actions"],
        ),
    },
]
for _tool in TOOL_SCHEMAS:
    _tool["strict"] = True

_client = None


def llm_client():
    """The Anthropic client (official SDK), created on first use."""
    global _client
    if _client is None:
        import anthropic

        # Every outgoing call needs a timeout; one retry keeps an investigation short.
        _client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key, timeout=20.0, max_retries=1
        )
    return _client


def run_llm(ctx: ToolContext, inv: Investigation, client=None) -> None:
    """The model picks the tools; the guardrails in call_tool still apply."""
    client = client or llm_client()
    brief = (
        f"Alert {ctx.alert.get('id')}: {ctx.alert['type']} ({ctx.alert['severity']}) for "
        f"truck {ctx.alert['truck_id']}. {ctx.alert.get('explanation', '')}"
    )
    messages: list[dict] = [{"role": "user", "content": brief}]
    for _ in range(MAX_TURNS):
        response = client.messages.create(
            model=MODEL,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            tools=TOOL_SCHEMAS,
            output_config={"effort": "low"},  # small task, keep it fast
            messages=messages,
        )
        if response.stop_reason == "refusal":
            inv.error = "the model declined"
            break
        messages.append({"role": "assistant", "content": response.content})
        uses = [b for b in response.content if b.type == "tool_use"]
        if not uses:
            break
        results = []
        for block in uses:
            out, is_error = call_tool(ctx, inv, block.name, dict(block.input or {}))
            result = {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(out)}
            if is_error:
                result["is_error"] = True
            results.append(result)
        messages.append({"role": "user", "content": results})  # all results in one message
        if inv.verdict is not None:
            break


# --- Entry point -------------------------------------------------------------------


def engine_for(configured: str, api_key: str) -> str | None:
    if configured == "off":
        return None
    if configured == "auto":
        return "llm" if api_key else "playbook"
    return configured


def investigate(ctx: ToolContext, engine: str, client=None) -> Investigation:
    inv = Investigation(ctx.alert.get("id", 0), ctx.alert["truck_id"], ctx.alert["type"], engine)
    try:
        if engine == "llm":
            run_llm(ctx, inv, client)
        else:
            run_playbook(ctx, inv)
    except Exception:  # an investigation must never take the backend down
        log.exception("investigation of alert %s failed", inv.alert_id)
        inv.error = "the investigation failed (details in the server logs)"
    if inv.verdict is None:
        # No verdict: the safe default leaves the alert as it is and keeps watching.
        inv.verdict, inv.confidence = "watch", 0.0
        inv.summary = inv.summary or "The investigation ended without a verdict."
    inv.status = "failed" if inv.error and not inv.steps else "done"
    inv.finished_at = datetime.now(UTC).isoformat()
    return inv
