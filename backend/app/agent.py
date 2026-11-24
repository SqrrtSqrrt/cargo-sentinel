"""The "AI agent" step: turns a raw detection into a risk score and a
one-sentence explanation a dispatcher can act on.

For now the explanation comes from templates, so the demo works without an
API key. If ANTHROPIC_API_KEY is set, `explain()` asks an LLM to write the
sentence instead and falls back to the template on any error.

Every explanation ends with the evidence the detection engine collected, so
the dispatcher can see why, not only what.
"""

from __future__ import annotations

import anthropic

from .config import settings

BASE_SCORES = {
    "GPS_SPOOFING": 90,
    "JAMMING_SUSPECTED": 80,
    "REPORT_INTEGRITY": 85,
    "DEVICE_TAMPERING": 90,
    "LOCATION_UNVERIFIABLE": 55,
    "LOCATION_UNCERTAIN": 50,
    "COVERAGE_GAP": 15,
    "KNOWN_OUTAGE": 10,
}

TEMPLATES = {
    "GPS_SPOOFING": (
        "{truck} reports a GPS position the Telstra network does not confirm. "
        "The network places it about {gap_km} km away{accuracy}, "
        "so the GPS feed is probably being spoofed."
    ),
    "JAMMING_SUSPECTED": (
        "{truck} dropped off the network and no known outage or coverage gap explains it, "
        "which points to deliberate jamming or tampering. "
        "Last network position is shown on the map."
    ),
    "LOCATION_UNCERTAIN": (
        "{truck}'s GPS does not fully match the network position. "
        "Worth watching, not yet an incident."
    ),
    "LOCATION_UNVERIFIABLE": (
        "{truck} keeps reporting, but the Telstra network has not been able to confirm "
        "its position for several minutes, so its GPS can't be trusted for now."
    ),
    "REPORT_INTEGRITY": (
        "A report for {truck} failed the integrity checks and was rejected. "
        "Someone may be sending fake positions for this truck."
    ),
    "DEVICE_TAMPERING": (
        "{truck}'s tracker SIM is no longer where it should be: it was moved to another "
        "device or taken out of service, so its GPS and network position no longer "
        "follow the truck."
    ),
    "KNOWN_OUTAGE": (
        "{truck} lost signal inside a known Telstra outage, so no alert was raised. "
        "Monitoring until it reconnects."
    ),
    "COVERAGE_GAP": (
        "{truck} lost signal in a known coverage gap, so no alert was raised yet. "
        "If it stays silent longer than trucks usually take to cross it, this becomes an alert."
    ),
}

# Used when there is no network position to quote a distance from.
NO_GAP_TEMPLATES = {
    "GPS_SPOOFING": "{truck}'s GPS track is not physically possible, "
    "so the GPS feed is probably being spoofed.",
}


def score(alert_type: str, repeat_count: int = 0, strength: int = 0) -> int:
    """Base score per type, bumped when the same truck keeps triggering and
    when the evidence is well past the alert threshold."""
    return min(100, BASE_SCORES.get(alert_type, 50) + 5 * repeat_count + strength)


def explain(
    alert_type: str,
    truck_id: str,
    gap_km: float | None = None,
    radius_km: float | None = None,
    evidence: list[dict] | None = None,
) -> str:
    template = TEMPLATES[alert_type]
    if gap_km is None and alert_type in NO_GAP_TEMPLATES:
        template = NO_GAP_TEMPLATES[alert_type]
    accuracy = f" (network accuracy ±{radius_km:.1f} km)" if radius_km else ""
    text = template.format(truck=truck_id, gap_km=round(gap_km or 0, 1), accuracy=accuracy)
    details = evidence_sentence(evidence)
    if details:
        text = f"{text} {details}"
    if settings.anthropic_api_key:
        try:
            return _llm_explain(alert_type, truck_id, gap_km, text)
        except (anthropic.APIError, ValueError):
            pass
    return text


def evidence_sentence(evidence: list[dict] | None, limit: int = 3) -> str:
    """The strongest evidence items as one sentence."""
    if not evidence:
        return ""
    latest_per_kind: dict[str, dict] = {}
    for e in evidence:
        latest_per_kind[e["kind"]] = e
    ranked = sorted(reversed(latest_per_kind.values()), key=lambda e: -e["points"])[:limit]
    text = "; ".join(e["summary"] for e in ranked)
    return f"Evidence: {text[0].upper()}{text[1:]}."


_client = None


def _llm_client():
    """Official Anthropic SDK client, created on first use (timeout on every call)."""
    global _client
    if _client is None:
        _client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key, timeout=15.0, max_retries=1
        )
    return _client


def _llm_explain(alert_type: str, truck_id: str, gap_km: float | None, draft: str) -> str:
    prompt = (
        "You write one-sentence alerts for a truck fleet dispatcher. "
        f"Alert type: {alert_type}. Truck: {truck_id}. "
        f"Distance between GPS and network position: {gap_km} km. "
        f"Draft, with the evidence: {draft}\n"
        "Rewrite it in plain English, one or two sentences, no jargon, keep the key evidence."
    )
    response = _llm_client().messages.create(
        model=settings.anthropic_model,
        max_tokens=1024,  # room for adaptive thinking plus two sentences
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": prompt}],
    )
    # Read blocks by type: a response can start with thinking blocks.
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    if response.stop_reason == "refusal" or not text:
        raise ValueError("no explanation returned")
    return text
