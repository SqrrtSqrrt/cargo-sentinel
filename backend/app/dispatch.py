"""The Action step: what the dispatcher is told, and what happens if nobody reacts.

Signal, Insight and Decision happen in rules.py. Here:

- every alert carries a short playbook, `actions`: what to do now for that
  kind of alert;
- high alerts (and medium ones if DISPATCH_NOTIFY_MEDIUM) are pushed to
  DISPATCH_WEBHOOK_URL as a Slack-compatible message, with a map link to
  where the network places the truck;
- a high alert nobody acknowledges (POST /trucks/{id}/ack) within
  ESCALATE_AFTER_MIN is pushed again to ESCALATION_WEBHOOK_URL: the security
  team or the police liaison;
- an incident that resolves itself (the truck reconnects and checks out)
  is not escalated.

Without URLs, notifications are kept in the outbox only (GET /notifications),
so the demo works offline. Every outgoing call has a timeout.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

import httpx

from .config import settings

TIMEOUT_S = 3
DISPATCH_URL = settings.dispatch_webhook_url
ESCALATION_URL = settings.escalation_webhook_url
NOTIFY_MEDIUM = settings.dispatch_notify_medium
ESCALATE_AFTER = timedelta(minutes=settings.escalate_after_min)

PLAYBOOK = {
    "GPS_SPOOFING": [
        "Call the driver on a channel other than the tracker.",
        "Follow the truck on the network trail: its GPS is not trusted.",
        "No answer within 5 minutes: call the police with the network position.",
    ],
    "JAMMING_SUSPECTED": [
        "Call the driver on a channel other than the tracker.",
        "Send the nearest patrol or partner to the last network position.",
        "Check the planned stops: an unplanned stop here is a theft pattern.",
    ],
    "DEVICE_TAMPERING": [
        "Treat it as a theft in progress: the tracker SIM was moved or switched off.",
        "Call the driver and have the trailer checked.",
        "Ask Telstra to keep locating the SIM, and keep the evidence.",
    ],
    "REPORT_INTEGRITY": [
        "Someone is sending fake reports for this truck: trust only the network position.",
        "Check the tracker's credentials and rotate its key.",
    ],
    "LOCATION_UNVERIFIABLE": [
        "Watch the truck: the network can't confirm its GPS right now.",
        "Call the driver if it lasts more than 15 minutes.",
    ],
    "LOCATION_UNCERTAIN": ["Watch only: the network checks every report."],
    "KNOWN_OUTAGE": ["No action: Telstra outage. The alert comes back if the silence outlasts it."],
    "COVERAGE_GAP": ["No action: dead zone. The alert comes back if the silence lasts too long."],
}

_http: httpx.Client | None = None


def _client() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(timeout=TIMEOUT_S)
    return _http


def actions_for(alert_type: str) -> list[str]:
    return list(PLAYBOOK.get(alert_type, []))


def map_link(lat: float, lon: float) -> str:
    return (
        f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=13/{lat:.5f}/{lon:.5f}"
    )


def message(alert: dict, escalation: bool = False) -> dict:
    """A Slack-compatible message ({"text": ...}), with the alert itself attached."""
    lines = []
    if escalation:
        lines.append(f"ESCALATION: not acknowledged within {ESCALATE_AFTER.seconds // 60} min.")
    lines.append(f"{alert['severity'].upper()} · {alert['type']} · {alert['truck_id']}")
    lines.append(alert["explanation"])
    actions = alert.get("actions") or actions_for(alert["type"])
    if actions:
        lines.append("What to do:")
        lines += [f"- {a}" for a in actions]
    net = alert.get("network_position")
    if net:
        link = map_link(net["lat"], net["lon"])
        lines.append(f"Network position (±{net['radius_m'] / 1000:.1f} km): {link}")
    return {"text": "\n".join(lines), "alert": alert}


class Dispatcher:
    """Sends notifications and keeps track of high alerts nobody has acknowledged."""

    def __init__(self) -> None:
        self.outbox: deque = deque(maxlen=200)
        self.open: dict[str, dict] = {}  # truck_id -> {"alert", "since", "escalated"}

    def on_alert(self, alert: dict, now: datetime) -> dict | None:
        """A new alert was raised. Returns the notification sent, if any."""
        severity = alert["severity"]
        if severity == "high":
            item = self.open.get(alert["truck_id"])
            if item is None:
                self.open[alert["truck_id"]] = {"alert": alert, "since": now, "escalated": False}
            else:
                # Still unacknowledged: keep the clock running from the first alert.
                item["alert"] = alert
        if severity == "high" or (severity == "medium" and NOTIFY_MEDIUM):
            return self._send(DISPATCH_URL, "dispatch", alert, now)
        return None

    def resolved(self, truck_id: str) -> None:
        """The truck checks out again: nothing left to escalate."""
        self.open.pop(truck_id, None)

    def acknowledge(self, truck_id: str) -> None:
        self.open.pop(truck_id, None)

    def escalate(self, now: datetime) -> list[dict]:
        """Escalate every high alert left unacknowledged for ESCALATE_AFTER."""
        sent = []
        for item in self.open.values():
            if not item["escalated"] and now - item["since"] >= ESCALATE_AFTER:
                item["escalated"] = True
                sent.append(self._send(ESCALATION_URL, "escalation", item["alert"], now))
        return sent

    def note(self, alert: dict, text: str, now: datetime, urgent: bool = False) -> dict:
        """A message from the AI investigator about an alert, to the dispatcher."""
        prefix = "URGENT · " if urgent else ""
        body = f"{prefix}AI investigation · {alert['type']} · {alert['truck_id']}\n{text}"
        return self._send(DISPATCH_URL, "investigation", alert, now, body)

    def _send(
        self, url: str, channel: str, alert: dict, now: datetime, text: str | None = None
    ) -> dict:
        record = {
            "time": now.isoformat(),
            "channel": channel,
            "truck_id": alert["truck_id"],
            "alert_id": alert.get("id"),
            "type": alert["type"],
        }
        if not url:
            record.update(status="logged", detail="no webhook configured")
        else:
            try:
                body = (
                    {"text": text, "alert": alert}
                    if text
                    else message(alert, channel == "escalation")
                )
                r = _client().post(url, json=body, timeout=TIMEOUT_S)
                ok = r.status_code < 300
                record.update(status="sent" if ok else "failed", detail=f"HTTP {r.status_code}")
            except httpx.HTTPError as exc:
                record.update(status="failed", detail=type(exc).__name__)
        self.outbox.append(record)
        return record
