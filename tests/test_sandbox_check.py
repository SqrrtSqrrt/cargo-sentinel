"""scripts/sandbox_check.py, run against fake Telstra and Control Center answers
(httpx.MockTransport): no real network call."""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from app import telstra_client as tc

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "telstra"


def load_script():
    spec = importlib.util.spec_from_file_location(
        "sandbox_check", ROOT / "scripts" / "sandbox_check.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def telstra(request):
    path = request.url.path
    if path == tc.RETRIEVE_PATH:
        return httpx.Response(200, json=fixture("retrieve_circle.json"))
    if path == tc.VERIFY_PATH:
        radius = json.loads(request.content)["area"]["radius"]
        if radius < 1000:
            return httpx.Response(
                422, json={"status": 422, "code": "LOCATION_VERIFICATION.INVALID_AREA"}
            )
        return httpx.Response(200, json=fixture("verify_true.json"))
    if path == tc.OUTAGES_PATH:
        return httpx.Response(200, json=fixture("outages.json"))
    if path == tc.REACHABILITY_SUBSCRIPTIONS_PATH:
        return httpx.Response(201, json=fixture("subscription_created.json"))
    return httpx.Response(404)


@pytest.fixture
def fake_apis(monkeypatch):
    monkeypatch.setattr(tc, "MODE", "sandbox")
    monkeypatch.setattr(tc, "TOKEN", "test-token")
    monkeypatch.setattr(tc, "TOKENS", {"NETWORK_AVAILABILITY": "na-token"})
    monkeypatch.setattr(tc, "CC_USER", "u")
    monkeypatch.setattr(tc, "CC_API_KEY", "k")
    monkeypatch.setattr(
        tc, "_http", httpx.Client(base_url="https://t.test", transport=httpx.MockTransport(telstra))
    )
    cc = httpx.MockTransport(
        lambda r: httpx.Response(200, json=fixture("control_center_device.json"))
    )
    monkeypatch.setattr(tc, "_cc_http", httpx.Client(base_url="https://cc.test", transport=cc))


def test_sandbox_check_answers_the_checklist(fake_apis, tmp_path, monkeypatch, capsys):
    script = load_script()
    monkeypatch.setattr(script, "FIXTURES", tmp_path / "recorded")
    report = tmp_path / "report.json"
    code = script.main(
        [
            "--phone",
            "+61400000099",
            "--postcode",
            "2450",
            "--sink-url",
            "https://example.test/events/connectivity",
            "--iccid",
            "8961000000000000001",
            "--repeat",
            "3",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    found = json.loads(report.read_text())["found"]
    assert found["V9_auth"]["LOCATION_RETRIEVAL"] == "static TELSTRA_TOKEN"
    assert found["V9_auth"]["NETWORK_AVAILABILITY"] == "static TELSTRA_NETWORK_AVAILABILITY_TOKEN"
    assert found["V4_radius_m"] == {"min": 800, "median": 800, "max": 800}
    assert found["V3_radius_answers"] == {
        "500": "INVALID_AREA",
        "1000": "TRUE",
        "2000": "TRUE",
        "5000": "TRUE",
    }
    assert "qs15-h556-rt89-1298" in found["V8_subscription"]
    assert "imei='3569" in found["V12_control_center"]  # masked, but present
    saved = sorted(p.name for p in (tmp_path / "recorded").iterdir())
    assert "retrieve_0.json" in saved and "control_center_device.json" in saved
    # Phone numbers never end up in the report or the fixtures.
    assert "61400000099" not in report.read_text()
    assert "61400000099" not in (tmp_path / "recorded" / "control_center_device.json").read_text()


def test_sandbox_check_refuses_mock_mode(capsys):
    assert load_script().main(["--phone", "+61400000099"]) == 2


def test_anonymize():
    script = load_script()
    out = script.anonymize(
        {
            "device": {"phoneNumber": "+61412345678"},
            "center": {"latitude": -28.123456, "longitude": 153.98765},
        }
    )
    assert out == {
        "device": {"phoneNumber": "+61400000000"},
        "center": {"latitude": -28.12, "longitude": 153.99},
    }
