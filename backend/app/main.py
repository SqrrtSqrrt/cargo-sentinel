"""CargoSentinel API.

Run from the backend/ folder:
    uvicorn app.main:app --reload
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import dispatch, fleet, investigator, rules, telstra_client
from .config import settings

log = logging.getLogger("cargo-sentinel")

# With real trackers, how often the watchdog looks for trackers gone quiet.
WATCHDOG_PERIOD_S = 30


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # With real devices the watchdog runs on the wall clock. In mock mode the
    # simulator drives it through POST /clock, because its time runs faster.
    task = asyncio.create_task(_watchdog_loop()) if telstra_client.MODE == "sandbox" else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="CargoSentinel", version="0.3.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamps need a timezone")
    return value


class PositionReport(BaseModel):
    """contracts/position.schema.json, enforced. A malformed report gets a 422."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    # Restricted characters: the dashboard renders it as HTML.
    truck_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    device_phone: str = Field(pattern=r"^\+?[0-9]{6,15}$")
    timestamp: datetime
    connected: bool
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    postcode: str | None = Field(default=None, max_length=10)
    suburb: str | None = Field(default=None, max_length=64)
    seq: int | None = Field(default=None, ge=0)
    fix: bool | None = None
    power: Literal["main", "battery", "lost"] | None = None
    sig: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    mock: dict | None = Field(default=None, alias="_mock")

    @model_validator(mode="after")
    def _check(self) -> PositionReport:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must both be set or both be null")
        _aware(self.timestamp)
        return self


class ConnectivityEvent(BaseModel):
    """A Loss of Connectivity event (CloudEvent, CAMARA Device Reachability Status).

    contracts/connectivity-event.schema.json. The format is an assumption until
    checked on the sandbox (docs/sandbox-checklist.md, V8).
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str = Field(min_length=1, max_length=200)
    type: str = Field(min_length=1, max_length=200)
    time: datetime
    data: dict
    mock: dict | None = Field(default=None, alias="_mock")

    @model_validator(mode="after")
    def _check(self) -> ConnectivityEvent:
        _aware(self.time)
        return self


class ClockTick(BaseModel):
    now: datetime

    @model_validator(mode="after")
    def _check(self) -> ClockTick:
        _aware(self.now)
        return self


# In-memory state is enough for a hackathon demo. FastAPI runs these handlers
# in a thread pool, so every access goes through _lock.
_lock = threading.RLock()  # reentrant: an inline investigation runs under it
trucks: dict[str, dict] = {}
alerts: list[dict] = []
repeats: dict[str, int] = defaultdict(int)
states: dict[str, rules.TruckState] = {}
fleet_view = rules.FleetView()
dispatcher = dispatch.Dispatcher()
stats = {
    "positions": 0,
    "signal_losses": 0,
    "alerts_raised": 0,
    "false_alarms_avoided": 0,
    "reports_rejected": 0,
    "telstra_errors": 0,
    "notifications": 0,
    "escalations": 0,
    "investigations": 0,
    "agent_escalations": 0,
}
# AI investigations by alert id (app/investigator.py)
investigations: dict[int, investigator.Investigation] = {}
# Investigations that call real APIs run off the request path.
_investigation_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="investigator")

# Only one alert of a given type per truck until the situation changes.
_open: dict[str, str] = {}
# Integrity alerts are tracked apart, so a forged report can't close a real incident.
_open_integrity: set[str] = set()
# Last answer per truck, returned again when the same report is delivered twice.
_last_result: dict[str, dict] = {}
# Ids of connectivity events already handled (the network may deliver twice).
_seen_events: dict[str, None] = {}


@app.get("/")
def health():
    return {"status": "ok", "env": settings.app_env, "telstra_mode": telstra_client.MODE}


@app.post("/positions")
def ingest(report: PositionReport):
    with _lock:
        return _ingest(report)


def _ingest(report: PositionReport) -> dict:
    pos = report.model_dump(by_alias=True, mode="json")
    if telstra_client.MODE != "mock":
        pos["_mock"] = None  # never let a client tell us what the network "sees"
    truck_id = pos["truck_id"]
    state = _state(truck_id)

    ts = rules.parse_ts(pos["timestamp"])
    if ts == state.last_ts and truck_id in _last_result:
        # Same report delivered twice (HTTP retry): same answer, nothing new.
        return {**_last_result[truck_id], "new": False}

    stats["positions"] += 1
    expected = fleet.expected_phone(truck_id, pos["device_phone"])
    now = datetime.now(UTC) if telstra_client.MODE == "sandbox" else None
    rejection = rules.check_integrity(pos, state, expected, now, fleet.signature_ok(pos))
    if rejection is not None:
        stats["reports_rejected"] += 1
        is_new = truck_id not in _open_integrity
        if is_new:
            _record(rejection)
            _open_integrity.add(truck_id)
        if truck_id in trucks:
            trucks[truck_id]["status"] = rejection["type"]
        return _remember(truck_id, {"status": rejection["type"], "alert": rejection, "new": is_new})
    _open_integrity.discard(truck_id)

    was_connected = trucks.get(truck_id, {}).get("connected", True)
    if was_connected and not pos["connected"]:
        stats["signal_losses"] += 1

    alert = rules.evaluate(pos, repeats[truck_id], state, fleet_view)
    stats["telstra_errors"] += state.api_errors

    status = "ok"
    is_new = False
    if alert:
        status = alert["type"]
        is_new = _open_if_new(truck_id, alert)
    else:
        _open.pop(truck_id, None)
        dispatcher.resolved(truck_id)
    _escalate(ts)

    trucks[truck_id] = {
        "truck_id": truck_id,
        "lat": pos.get("lat"),
        "lon": pos.get("lon"),
        "connected": pos["connected"],
        "status": status,
        "level": state.level,
        "score": round(state.score, 1),
        "last_seen": pos["timestamp"],
        "network_position": alert["network_position"] if alert else None,
        "network_trail": list(state.network_trail),
    }
    return _remember(truck_id, {"status": status, "alert": alert, "new": is_new})


def _state(truck_id: str) -> rules.TruckState:
    if truck_id not in states:
        states[truck_id] = rules.TruckState(iccid=fleet.iccid(truck_id))
    return states[truck_id]


def _silence_alert(truck_id: str, state: rules.TruckState, alert: dict | None) -> bool:
    """Record a silence alert raised outside a report. True if it is a new alert."""
    if alert is None:
        return False
    stats["telstra_errors"] += state.api_errors
    entry = trucks.setdefault(truck_id, {"truck_id": truck_id, "lat": None, "lon": None})
    if entry.get("connected", True):
        stats["signal_losses"] += 1
    entry.update(
        connected=False,
        status=alert["type"],
        level=state.level,
        network_position=alert["network_position"],
    )
    return _open_if_new(truck_id, alert)


@app.post("/events/connectivity")
def connectivity_event(event: ConnectivityEvent, authorization: str | None = Header(None)):
    """Loss of Connectivity webhook: the network says a device dropped off or came back."""
    if settings.loc_webhook_token:
        expected = f"Bearer {settings.loc_webhook_token}"
        if not hmac.compare_digest((authorization or "").encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="bad or missing bearer token")
    elif telstra_client.MODE != "mock":
        # Anyone could fake a disconnection and flood the dispatcher.
        raise HTTPException(status_code=503, detail="LOC_WEBHOOK_TOKEN is not set")

    phone = (event.data.get("device") or {}).get("phoneNumber")
    with _lock:
        truck_id = fleet.truck_for_phone(phone)
        if truck_id is None:
            return {"status": "ignored", "reason": "unknown device"}
        if event.id in _seen_events:
            return {"status": "duplicate"}
        _seen_events[event.id] = None
        while len(_seen_events) > 1000:
            _seen_events.pop(next(iter(_seen_events)))

        state = _state(truck_id)
        mock = event.mock if telstra_client.MODE == "mock" else None
        if event.type == telstra_client.EVENT_DISCONNECTED:
            alert = rules.evaluate_disconnect(
                truck_id, phone, event.time, repeats[truck_id], state, fleet_view, mock
            )
            is_new = _silence_alert(truck_id, state, alert)
            return {"status": alert["type"] if alert else "ok", "alert": alert, "new": is_new}
        if event.type in (telstra_client.EVENT_REACHABLE_DATA, telstra_client.EVENT_REACHABLE_SMS):
            rules.note_reachable(state)
            return {"status": "noted"}
        return {"status": "ignored", "reason": "event type not handled"}


def sweep(now: datetime) -> list[dict]:
    """Watchdog: raise silence alerts for trucks that stopped reporting. Returns new alerts."""
    new = []
    for truck_id, state in states.items():
        phone = fleet.registered_phone(truck_id)
        if phone is None:
            continue
        alert = rules.evaluate_missing(truck_id, phone, now, repeats[truck_id], state, fleet_view)
        if _silence_alert(truck_id, state, alert):
            new.append(alert)
    _escalate(now)
    return new


def _escalate(now: datetime) -> None:
    stats["escalations"] += len(dispatcher.escalate(now))


@app.post("/clock")
def clock(tick: ClockTick):
    """Mock mode only: the simulator's clock. Runs the watchdog as of `now`."""
    if telstra_client.MODE != "mock":
        raise HTTPException(status_code=404, detail="the watchdog runs on the wall clock")
    with _lock:
        return {"alerts": sweep(tick.now)}


async def _watchdog_loop() -> None:
    while True:
        await asyncio.sleep(WATCHDOG_PERIOD_S)
        try:
            await asyncio.to_thread(_locked_sweep, datetime.now(UTC))
        except Exception:  # keep watching whatever happens
            log.exception("watchdog sweep failed")


def _locked_sweep(now: datetime) -> list[dict]:
    with _lock:
        return sweep(now)


def _open_if_new(truck_id: str, alert: dict) -> bool:
    if _open.get(truck_id) == alert["type"]:
        return False
    _record(alert)
    _open[truck_id] = alert["type"]
    return True


def _record(alert: dict) -> None:
    alert["id"] = len(alerts) + 1
    alert["acknowledged_at"] = None
    alerts.append(alert)
    if alert["severity"] == "info":
        stats["false_alarms_avoided"] += 1
    else:
        stats["alerts_raised"] += 1
        repeats[alert["truck_id"]] += 1
    if dispatcher.on_alert(alert, rules.parse_ts(alert["timestamp"])):
        stats["notifications"] += 1
    if alert["severity"] in ("medium", "high"):
        _start_investigation(alert)


def _start_investigation(alert: dict) -> None:
    """Hand a medium or high alert to the AI investigator (agentic step)."""
    engine = investigator.engine_for(settings.investigator_engine, settings.anthropic_api_key)
    state = states.get(alert["truck_id"])
    phone = fleet.registered_phone(alert["truck_id"])
    if engine is None or state is None or phone is None:
        return
    truck_id = alert["truck_id"]
    ctx = investigator.ToolContext(
        alert=alert,
        state=state,
        phone=phone,
        lock=_lock,
        nearby=lambda lat, lon, km: _nearby(truck_id, lat, lon, km),
        fleet_health=lambda: _fleet_health(truck_id, rules.parse_ts(alert["timestamp"])),
        notify=_agent_notify,
        escalate=_agent_escalate,
    )
    alert["investigation"] = {"status": "running", "engine": engine}
    if engine == "playbook" and telstra_client.MODE == "mock":
        _finish_investigation(alert, investigator.investigate(ctx, engine))  # instant, offline
    else:
        future = _investigation_pool.submit(investigator.investigate, ctx, engine)
        future.add_done_callback(lambda f: _finish_investigation(alert, f.result()))


def _finish_investigation(alert: dict, inv: investigator.Investigation) -> None:
    with _lock:
        if alert not in alerts:
            return  # /reset happened meanwhile
        investigations[alert["id"]] = inv
        alert["investigation"] = inv.public()
        stats["investigations"] += 1
        if inv.escalated:
            stats["agent_escalations"] += 1


def _nearby(exclude: str, lat: float, lon: float, radius_km: float) -> list[dict]:
    found = []
    for entry in trucks.values():
        if entry["truck_id"] == exclude:
            continue
        net = entry.get("network_position") or {}
        here = (entry.get("lat"), entry.get("lon"))
        if here[0] is None:
            here = (net.get("lat"), net.get("lon"))
        if here[0] is None:
            continue
        km = telstra_client.haversine_m(lat, lon, here[0], here[1]) / 1000
        if km <= radius_km:
            found.append(
                {
                    "truck_id": entry["truck_id"],
                    "distance_km": round(km, 1),
                    "status": entry.get("status"),
                    "connected": entry.get("connected", True),
                }
            )
    return sorted(found, key=lambda t: t["distance_km"])[:8]


def _fleet_health(exclude: str, now: datetime) -> dict:
    others = [s for tid, s in states.items() if tid != exclude]
    recent = [
        s for s in others if s.last_trusted and now - s.last_trusted[0] <= timedelta(minutes=5)
    ]
    return {"other_trucks": len(others), "confirmed_last_5_min": len(recent)}


def _agent_notify(alert: dict, text: str, urgent: bool) -> None:
    with _lock:
        dispatcher.note(alert, text, rules.parse_ts(alert["timestamp"]), urgent)
        stats["notifications"] += 1


def _agent_escalate(alert: dict, reason: str) -> None:
    """The investigator raises a medium alert to high: the dispatcher hears of it now."""
    with _lock:
        alert["severity"] = "high"
        alert["escalated_by"] = f"investigator: {reason}"
        if dispatcher.on_alert(alert, rules.parse_ts(alert["timestamp"])):
            stats["notifications"] += 1


def _remember(truck_id: str, result: dict) -> dict:
    _last_result[truck_id] = result
    return result


@app.get("/incidents")
def list_incidents(limit: int = 50):
    """AI investigations, newest first, with every step."""
    with _lock:
        recent = sorted(investigations.values(), key=lambda i: i.alert_id, reverse=True)
        return [asdict(i) for i in recent[:limit]]


@app.get("/incidents/{alert_id}")
def get_incident(alert_id: int):
    with _lock:
        inv = investigations.get(alert_id)
        if inv is None:
            raise HTTPException(status_code=404, detail="no investigation for this alert")
        return asdict(inv)


@app.get("/trucks")
def list_trucks():
    with _lock:
        return list(trucks.values())


@app.post("/trucks/{truck_id}/ack")
def acknowledge(truck_id: str):
    """An operator has dealt with the truck's incident: clear its alert level."""
    with _lock:
        state = states.get(truck_id)
        if state is None:
            raise HTTPException(status_code=404, detail="unknown truck")
        rules.acknowledge(state)
        _open.pop(truck_id, None)
        _open_integrity.discard(truck_id)
        dispatcher.acknowledge(truck_id)
        when = datetime.now(UTC).isoformat()
        for alert in alerts:
            if alert["truck_id"] == truck_id and alert["acknowledged_at"] is None:
                alert["acknowledged_at"] = when
        return {"status": "acknowledged", "truck_id": truck_id}


@app.get("/notifications")
def list_notifications(limit: int = 50):
    """What the Action step sent (or would have sent, without webhooks), newest first."""
    with _lock:
        return list(reversed(dispatcher.outbox))[:limit]


@app.get("/alerts")
def list_alerts(limit: int = 50):
    with _lock:
        return list(reversed(alerts))[:limit]


@app.get("/stats")
def get_stats():
    with _lock:
        return dict(stats)


@app.post("/reset")
def reset():
    global fleet_view, dispatcher
    with _lock:
        trucks.clear()
        alerts.clear()
        repeats.clear()
        states.clear()
        fleet_view = rules.FleetView()
        dispatcher = dispatch.Dispatcher()
        _open.clear()
        _open_integrity.clear()
        _last_result.clear()
        _seen_events.clear()
        investigations.clear()
        fleet.reset()
        for k in stats:
            stats[k] = 0
        return {"status": "reset"}
