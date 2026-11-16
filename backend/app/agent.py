"""The "AI agent" step: turns a raw detection into a risk score and a
one-sentence explanation a dispatcher can act on.

For now the explanation comes from templates, so the demo works without an
API key. If ANTHROPIC_API_KEY is set, `explain()` asks an LLM to write the
sentence instead and falls back to the template on any error.
"""

from __future__ import annotations

import os

BASE_SCORES = {
    "GPS_SPOOFING": 90,
    "JAMMING_SUSPECTED": 80,
    "LOCATION_UNCERTAIN": 50,
    "KNOWN_OUTAGE": 10,
}

TEMPLATES = {
    "GPS_SPOOFING": (
        "{truck} reports a GPS position the Telstra network does not confirm. "
        "The network places it about {gap_km} km away, so the GPS feed is probably being spoofed."
    ),
    "JAMMING_SUSPECTED": (
        "{truck} dropped off the network and Telstra reports no outage in the area, "
        "which points to deliberate jamming or tampering. Last network position is shown on the map."
    ),
    "LOCATION_UNCERTAIN": (
        "{truck}'s GPS only partly matches the network position. Worth watching, not yet an incident."
    ),
    "KNOWN_OUTAGE": (
        "{truck} lost signal inside a known Telstra outage, so no alert was raised. Monitoring until it reconnects."
    ),
}


def score(alert_type: str, repeat_count: int = 0) -> int:
    """Base score per type, bumped when the same truck keeps triggering."""
    return min(100, BASE_SCORES.get(alert_type, 50) + 5 * repeat_count)


def explain(alert_type: str, truck_id: str, gap_km: float | None = None) -> str:
    text = TEMPLATES[alert_type].format(truck=truck_id, gap_km=round(gap_km or 0, 1))
    if os.getenv("ANTHROPIC_API_KEY"):
        try:
            return _llm_explain(alert_type, truck_id, gap_km, text)
        except Exception:
            pass
    return text


def _llm_explain(alert_type: str, truck_id: str, gap_km: float | None, draft: str) -> str:
    import httpx

    prompt = (
        "You write one-sentence alerts for a truck fleet dispatcher. "
        f"Alert type: {alert_type}. Truck: {truck_id}. "
        f"Distance between GPS and network position: {gap_km} km. "
        f"Draft: {draft}\nRewrite it in plain English, one sentence, no jargon."
    )
    r = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"),
            "max_tokens": 120,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=15,
    )
    r.raise_for_status()
    return r.json()["content"][0]["text"].strip()
