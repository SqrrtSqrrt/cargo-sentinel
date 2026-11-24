"""The AI investigator: playbook verdicts, guardrails, and the Claude tool loop
driven by a scripted fake client. No real network or model call is made."""

import threading
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import agent, investigator, rules
from app.config import settings

T0 = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
KM_LAT = 1 / 111.2


def make_ctx(alert_type="GPS_SPOOFING", severity="high", net_km=0.0, radius=1500, **mock_extra):
    """A truck whose GPS sits at (-28.0, 153.4) and whose network fix is net_km south."""
    state = rules.TruckState()
    state.history = deque([(T0, -28.0, 153.4)], maxlen=15)
    state.last_ts = T0
    state.last_trusted = (T0, -28.0, 153.4)
    state.last_mock = {
        "network_lat": -28.0 - net_km * KM_LAT,
        "network_lon": 153.4,
        "network_radius_m": radius,
        **mock_extra,
    }
    alert = {
        "id": 7,
        "truck_id": "TRK-TEST",
        "type": alert_type,
        "severity": severity,
        "timestamp": T0.isoformat(),
        "explanation": "test",
        "evidence": [],
    }
    calls = {"notify": [], "escalate": []}

    def escalate(a, reason):
        a["severity"] = "high"
        calls["escalate"].append(reason)

    ctx = investigator.ToolContext(
        alert=alert,
        state=state,
        phone="+61400000099",
        lock=threading.RLock(),
        nearby=lambda lat, lon, km: calls.get("nearby", []),
        fleet_health=lambda: calls.get("health", {"other_trucks": 0, "confirmed_last_5_min": 0}),
        notify=lambda a, text, urgent: calls["notify"].append(text),
        escalate=escalate,
    )
    return ctx, calls


def tools_used(inv):
    return [s["tool"] for s in inv.steps]


# --- Playbook ------------------------------------------------------------------------


def test_playbook_confirms_spoofing_with_a_fresh_fix():
    ctx, calls = make_ctx(net_km=4.5)
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "escalate"
    assert "locate_now" in tools_used(inv)
    assert calls["escalate"] == []  # already high: nothing to raise
    assert inv.status == "done"


def test_playbook_raises_a_medium_alert_when_the_fresh_fix_is_far_off():
    ctx, calls = make_ctx("LOCATION_UNCERTAIN", "medium", net_km=10)
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "escalate"
    assert inv.escalated is True
    assert ctx.alert["severity"] == "high"
    assert len(calls["escalate"]) == 1


def test_playbook_keeps_watching_a_borderline_medium_alert():
    ctx, calls = make_ctx("LOCATION_UNCERTAIN", "medium", net_km=3)
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "watch"
    assert calls["escalate"] == []
    assert ctx.alert["severity"] == "medium"


def test_playbook_unlocatable_sim_while_others_are_fine_is_suspicious():
    ctx, calls = make_ctx("LOCATION_UNVERIFIABLE", "medium", unable_to_locate=True)
    calls["health"] = {"other_trucks": 5, "confirmed_last_5_min": 4}
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "escalate"
    assert "fleet_network_health" in tools_used(inv)
    assert ctx.alert["severity"] == "high"


def test_playbook_unlocatable_sim_with_no_other_truck_confirmed_is_a_platform_doubt():
    ctx, calls = make_ctx("LOCATION_UNVERIFIABLE", "medium", unable_to_locate=True)
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "watch"
    assert ctx.alert["severity"] == "medium"


def test_playbook_stale_fix_is_not_taken_as_fresh():
    old = (T0 - timedelta(minutes=20)).isoformat()
    ctx, calls = make_ctx("LOCATION_UNVERIFIABLE", "medium", location_time=old)
    calls["health"] = {"other_trucks": 3, "confirmed_last_5_min": 3}
    inv = investigator.investigate(ctx, "playbook")
    assert "min old" in inv.steps[[s["tool"] for s in inv.steps].index("locate_now")]["outcome"]
    assert inv.verdict == "escalate"


def test_playbook_silence_explained_by_an_outage():
    ctx, _ = make_ctx("JAMMING_SUSPECTED", "high", outage_in_area=True)
    ctx.state.silence = rules.Silence(start=T0)
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "watch"
    assert ctx.alert["severity"] == "high"  # never lowered


def test_playbook_silence_shared_with_nearby_trucks_is_likely_a_dead_zone():
    ctx, calls = make_ctx("JAMMING_SUSPECTED", "high")
    ctx.state.silence = rules.Silence(start=T0)
    calls["nearby"] = [
        {"truck_id": "A", "connected": False},
        {"truck_id": "B", "connected": False},
    ]
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "likely_benign"
    assert ctx.alert["severity"] == "high"  # an opinion, not a downgrade


def test_playbook_forged_reports_point_to_the_real_sim():
    ctx, _ = make_ctx("REPORT_INTEGRITY", "high")
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "escalate"
    assert "real SIM" in inv.summary


def test_playbook_device_change_is_tampering():
    ctx, _ = make_ctx("LOCATION_UNCERTAIN", "medium", imei="351111111111111")
    ctx.state.expected_imei = "356938035643809"
    inv = investigator.investigate(ctx, "playbook")
    assert inv.verdict == "escalate"
    assert ctx.alert["severity"] == "high"


# --- Guardrails ------------------------------------------------------------------------


def test_tool_budget_is_enforced():
    ctx, _ = make_ctx()
    inv = investigator.Investigation(7, "TRK-TEST", "GPS_SPOOFING", "llm")
    for _ in range(investigator.MAX_TOOL_CALLS):
        investigator.call_tool(ctx, inv, "get_truck_context", {})
    result, is_error = investigator.call_tool(ctx, inv, "locate_now", {})
    assert is_error and "budget" in result["error"]
    # finish is still allowed, so the investigation can end properly
    _, is_error = investigator.call_tool(
        ctx,
        inv,
        "finish",
        {"verdict": "watch", "confidence": 0.5, "summary": "s", "recommended_actions": []},
    )
    assert not is_error


def test_high_alert_cannot_be_escalated_again_and_dispatcher_hears_once():
    ctx, calls = make_ctx()
    inv = investigator.Investigation(7, "TRK-TEST", "GPS_SPOOFING", "llm")
    result, _ = investigator.call_tool(ctx, inv, "escalate_alert", {"reason": "x"})
    assert result["escalated"] is False
    investigator.call_tool(ctx, inv, "notify_dispatcher", {"message": "a", "priority": "normal"})
    second, _ = investigator.call_tool(
        ctx, inv, "notify_dispatcher", {"message": "b", "priority": "urgent"}
    )
    assert second["sent"] is False
    assert calls["notify"] == ["a"]


def test_unknown_tool_and_bad_verdict_are_errors():
    ctx, _ = make_ctx()
    inv = investigator.Investigation(7, "TRK-TEST", "GPS_SPOOFING", "llm")
    _, is_error = investigator.call_tool(ctx, inv, "close_alert", {})
    assert is_error
    result, is_error = investigator.call_tool(ctx, inv, "finish", {"verdict": "close"})
    assert is_error and inv.verdict is None


def test_engine_choice():
    assert investigator.engine_for("auto", "") == "playbook"
    assert investigator.engine_for("auto", "sk-test") == "llm"
    assert investigator.engine_for("off", "sk-test") is None
    assert investigator.engine_for("playbook", "sk-test") == "playbook"


# --- Claude loop with a scripted fake client ------------------------------------------


def tool_use(name, args, id_):
    return SimpleNamespace(type="tool_use", name=name, input=args, id=id_)


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **kwargs):
        # snapshot: the loop keeps appending to the same messages list
        self.requests.append({**kwargs, "messages": list(kwargs.get("messages", []))})
        return self.responses.pop(0)


def test_llm_loop_runs_the_tools_the_model_picks():
    ctx, calls = make_ctx("LOCATION_UNCERTAIN", "medium", net_km=10)
    client = FakeClient(
        [
            SimpleNamespace(
                stop_reason="tool_use",
                content=[
                    SimpleNamespace(type="thinking", thinking="", signature="sig"),
                    tool_use("locate_now", {}, "t1"),
                    tool_use("check_device", {}, "t2"),
                ],
            ),
            SimpleNamespace(
                stop_reason="tool_use",
                content=[
                    tool_use("escalate_alert", {"reason": "fresh fix 10 km off"}, "t3"),
                    tool_use(
                        "finish",
                        {
                            "verdict": "escalate",
                            "confidence": 0.9,
                            "summary": "The truck is 10 km from its GPS.",
                            "recommended_actions": ["Call the driver."],
                        },
                        "t4",
                    ),
                ],
            ),
        ]
    )
    inv = investigator.investigate(ctx, "llm", client)
    assert inv.verdict == "escalate"
    assert inv.escalated and ctx.alert["severity"] == "high"
    assert tools_used(inv) == ["locate_now", "check_device", "escalate_alert", "finish"]
    first = client.requests[0]
    assert first["model"] == settings.anthropic_model == "claude-haiku-5-5"
    assert first["output_config"] == {"effort": "low"}
    assert "temperature" not in first
    assert all(t["strict"] for t in first["tools"])
    # both tool results of a turn go back in one user message, matched by id
    results = client.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]


def test_llm_that_never_finishes_leaves_a_safe_verdict():
    ctx, _ = make_ctx()
    client = FakeClient(
        [
            SimpleNamespace(stop_reason="tool_use", content=[tool_use("close_alert", {}, "x")]),
            SimpleNamespace(
                stop_reason="end_turn", content=[SimpleNamespace(type="text", text="done")]
            ),
        ]
    )
    inv = investigator.investigate(ctx, "llm", client)
    assert inv.verdict == "watch" and inv.confidence == 0.0
    assert ctx.alert["severity"] == "high"
    assert client.requests[1]["messages"][-1]["content"][0]["is_error"] is True


def test_llm_refusal_and_crashes_never_break_the_backend():
    ctx, _ = make_ctx()
    refused = FakeClient([SimpleNamespace(stop_reason="refusal", content=[])])
    inv = investigator.investigate(ctx, "llm", refused)
    assert inv.error == "the model declined" and inv.verdict == "watch"

    class Broken:
        messages = SimpleNamespace(create=lambda **k: (_ for _ in ()).throw(RuntimeError("boom")))

    inv = investigator.investigate(ctx, "llm", Broken())
    assert inv.status == "failed"
    assert "boom" not in inv.error  # exception text stays in the server logs


# --- Explanations through the official SDK ----------------------------------------------


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setattr(agent, "settings", replace(settings, anthropic_api_key="sk-test"))


def test_explanation_reads_text_after_thinking_blocks(with_key, monkeypatch):
    reply = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(type="thinking", thinking="", signature="s"),
            SimpleNamespace(type="text", text="TRK-002's GPS is 4.5 km off: call the driver."),
        ],
    )
    monkeypatch.setattr(agent, "_client", FakeClient([reply]))
    text = agent.explain("GPS_SPOOFING", "TRK-002", 4.5)
    assert text == "TRK-002's GPS is 4.5 km off: call the driver."


def test_explanation_falls_back_to_the_template_on_refusal(with_key, monkeypatch):
    monkeypatch.setattr(
        agent, "_client", FakeClient([SimpleNamespace(stop_reason="refusal", content=[])])
    )
    assert agent.explain("GPS_SPOOFING", "TRK-002", 4.5).startswith("TRK-002 reports a GPS")
