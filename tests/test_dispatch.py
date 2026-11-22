"""The Action step: playbook, notifications and escalation. Webhooks go through
httpx.MockTransport, so no real network call is made."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import agent, dispatch

T0 = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)


def alert(alert_type="GPS_SPOOFING", severity="high", truck="TRK-002", **extra):
    return {
        "id": 1,
        "truck_id": truck,
        "timestamp": T0.isoformat(),
        "type": alert_type,
        "severity": severity,
        "explanation": f"{truck} test alert.",
        "network_position": {"lat": -28.15, "lon": 153.43, "radius_m": 1500.0},
        "actions": dispatch.actions_for(alert_type),
        **extra,
    }


@pytest.fixture
def webhooks(monkeypatch):
    """Configure both webhooks and record what is posted to them."""
    posted = []

    def handler(request):
        posted.append(
            (str(request.url), json.loads(request.content), request.extensions["timeout"])
        )
        return httpx.Response(200)

    monkeypatch.setattr(dispatch, "DISPATCH_URL", "https://hooks.test/dispatch")
    monkeypatch.setattr(dispatch, "ESCALATION_URL", "https://hooks.test/escalation")
    monkeypatch.setattr(dispatch, "_http", httpx.Client(transport=httpx.MockTransport(handler)))
    return posted


def test_every_alert_type_has_a_playbook():
    for alert_type in agent.TEMPLATES:
        assert dispatch.actions_for(alert_type), alert_type


def test_high_alert_is_pushed_to_the_dispatcher(webhooks):
    record = dispatch.Dispatcher().on_alert(alert(), T0)
    assert record["status"] == "sent"
    url, body, timeout = webhooks[0]
    assert url == "https://hooks.test/dispatch"
    assert "GPS_SPOOFING" in body["text"]
    assert "What to do:" in body["text"]
    assert "openstreetmap.org/?mlat=-28.15000&mlon=153.43000" in body["text"]
    assert body["alert"]["truck_id"] == "TRK-002"
    assert timeout["read"] == dispatch.TIMEOUT_S


def test_medium_and_info_alerts_are_not_pushed_by_default(webhooks):
    d = dispatch.Dispatcher()
    assert d.on_alert(alert("LOCATION_UNCERTAIN", "medium"), T0) is None
    assert d.on_alert(alert("COVERAGE_GAP", "info"), T0) is None
    assert webhooks == []


def test_medium_alerts_can_be_pushed(webhooks, monkeypatch):
    monkeypatch.setattr(dispatch, "NOTIFY_MEDIUM", True)
    assert (
        dispatch.Dispatcher().on_alert(alert("LOCATION_UNCERTAIN", "medium"), T0)["status"]
        == "sent"
    )


def test_unacknowledged_high_alert_is_escalated_once(webhooks):
    d = dispatch.Dispatcher()
    d.on_alert(alert(), T0)
    assert d.escalate(T0 + timedelta(minutes=4)) == []
    escalated = d.escalate(T0 + timedelta(minutes=5))
    assert [e["channel"] for e in escalated] == ["escalation"]
    assert webhooks[-1][0] == "https://hooks.test/escalation"
    assert webhooks[-1][1]["text"].startswith("ESCALATION")
    assert d.escalate(T0 + timedelta(minutes=10)) == []


def test_acknowledged_or_resolved_alert_is_not_escalated(webhooks):
    d = dispatch.Dispatcher()
    d.on_alert(alert(truck="TRK-A"), T0)
    d.on_alert(alert("JAMMING_SUSPECTED", truck="TRK-B"), T0)
    d.acknowledge("TRK-A")
    d.resolved("TRK-B")
    assert d.escalate(T0 + timedelta(minutes=30)) == []


def test_without_webhooks_notifications_stay_in_the_outbox():
    d = dispatch.Dispatcher()
    assert d.on_alert(alert(), T0)["status"] == "logged"
    assert d.outbox[-1]["detail"] == "no webhook configured"


def test_failed_webhook_is_recorded_not_raised(monkeypatch):
    def down(request):
        raise httpx.ConnectTimeout("down", request=request)

    monkeypatch.setattr(dispatch, "DISPATCH_URL", "https://hooks.test/dispatch")
    monkeypatch.setattr(dispatch, "_http", httpx.Client(transport=httpx.MockTransport(down)))
    record = dispatch.Dispatcher().on_alert(alert(), T0)
    assert (record["status"], record["detail"]) == ("failed", "ConnectTimeout")
