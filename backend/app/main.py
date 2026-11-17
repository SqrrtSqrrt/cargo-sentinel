"""CargoSentinel API.

Run from the backend/ folder:
    uvicorn app.main:app --reload
"""

from __future__ import annotations

from collections import defaultdict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import rules, telstra_client
from .config import settings

app = FastAPI(title="CargoSentinel", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# In-memory state is enough for a hackathon demo.
trucks: dict[str, dict] = {}
alerts: list[dict] = []
repeats: dict[str, int] = defaultdict(int)
stats = {"positions": 0, "signal_losses": 0, "alerts_raised": 0, "false_alarms_avoided": 0}

# Only one alert of a given type per truck until the situation changes.
_open: dict[str, str] = {}


@app.get("/")
def health():
    return {"status": "ok", "env": settings.app_env, "telstra_mode": telstra_client.MODE}


@app.post("/positions")
def ingest(pos: dict):
    stats["positions"] += 1
    was_connected = trucks.get(pos["truck_id"], {}).get("connected", True)
    if was_connected and not pos.get("connected", True):
        stats["signal_losses"] += 1

    alert = rules.evaluate(pos, repeats[pos["truck_id"]])

    status = "ok"
    is_new = False
    if alert:
        status = alert["type"]
        if _open.get(pos["truck_id"]) != alert["type"]:
            is_new = True
            alert["id"] = len(alerts) + 1
            alerts.append(alert)
            _open[pos["truck_id"]] = alert["type"]
            repeats[pos["truck_id"]] += 1
            if alert["type"] == "KNOWN_OUTAGE":
                stats["false_alarms_avoided"] += 1
            else:
                stats["alerts_raised"] += 1
    else:
        _open.pop(pos["truck_id"], None)

    trucks[pos["truck_id"]] = {
        "truck_id": pos["truck_id"],
        "lat": pos.get("lat"),
        "lon": pos.get("lon"),
        "connected": pos.get("connected", True),
        "status": status,
        "last_seen": pos["timestamp"],
        "network_position": alert["network_position"] if alert else None,
    }
    return {"status": status, "alert": alert, "new": is_new}


@app.get("/trucks")
def list_trucks():
    return list(trucks.values())


@app.get("/alerts")
def list_alerts(limit: int = 50):
    return list(reversed(alerts))[:limit]


@app.get("/stats")
def get_stats():
    return stats


@app.post("/reset")
def reset():
    trucks.clear()
    alerts.clear()
    repeats.clear()
    _open.clear()
    for k in stats:
        stats[k] = 0
    return {"status": "reset"}
