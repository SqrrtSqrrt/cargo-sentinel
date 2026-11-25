"""telstra_client: CAMARA geometry in mock mode, and parsing of API answers in
sandbox mode. Sandbox tests go through httpx.MockTransport: no real network
call is ever made."""

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app import telstra_client as tc

FIXTURES = Path(__file__).parent / "fixtures" / "telstra"
PHONE = "+61400000099"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


# --- Mock mode follows the CAMARA rules ------------------------------------


def test_true_when_network_area_is_inside_the_circle():
    mock = {"network_lat": -28.0, "network_lon": 153.4, "network_radius_m": 500}
    assert tc.verify_location(PHONE, -28.0, 153.4, 2000, mock).result == "TRUE"


def test_partial_when_the_network_area_is_bigger_than_the_circle():
    # Rural: a 10 km network radius can never fit in a 2 km circle, even on target.
    mock = {"network_lat": -28.0, "network_lon": 153.4, "network_radius_m": 10_000}
    result = tc.verify_location(PHONE, -28.0, 153.4, 2000, mock)
    assert result.result == "PARTIAL"
    assert result.match_rate == 4  # (2 / 10) squared


def test_false_only_when_the_areas_do_not_overlap():
    mock = {"network_lat": -28.2, "network_lon": 153.4}  # 22 km away, default 1.5 km radius
    assert tc.verify_location(PHONE, -28.0, 153.4, 2000, mock).result == "FALSE"


def test_mock_device_the_network_cannot_find():
    mock = {"network_lat": -28.0, "network_lon": 153.4, "unable_to_locate": True}
    result = tc.retrieve_location(PHONE, mock)
    assert result == tc.NetworkUnavailable("UNABLE_TO_LOCATE")
    assert not result.is_api_error


def test_missing_mock_data_is_not_a_match():
    assert isinstance(tc.verify_location(PHONE, -28.0, 153.4, 2000, None), tc.NetworkUnavailable)


def test_circle_overlap():
    assert tc.circle_overlap_m2(0, 1, 1) == pytest.approx(math.pi)
    assert tc.circle_overlap_m2(3, 1, 1) == 0
    assert tc.circle_overlap_m2(1, 1, 1) == pytest.approx(2 * math.pi / 3 - math.sqrt(3) / 2)


def test_mock_reports_the_time_of_the_fix():
    mock = {"network_lat": -28.0, "network_lon": 153.4, "location_time": "2026-11-20T02:50:00Z"}
    fix = tc.retrieve_location(PHONE, mock)
    assert fix.last_location_time == datetime(2026, 11, 20, 2, 50, tzinfo=UTC)


# --- Sandbox mode, against fixtures ------------------------------------------


@pytest.fixture
def sandbox(monkeypatch):
    """Route sandbox calls to a handler. Returns the list of requests made."""
    calls = []

    def install(handler):
        def recording(request):
            calls.append(request)
            return handler(request)

        monkeypatch.setattr(tc, "MODE", "sandbox")
        monkeypatch.setattr(tc, "TOKEN", "test-token")
        monkeypatch.setattr(tc, "TOKENS", {})
        transport = httpx.MockTransport(recording)
        monkeypatch.setattr(
            tc, "_http", httpx.Client(base_url="https://sandbox.test", transport=transport)
        )
        return calls

    return install


def reply(status, name):
    return lambda request: httpx.Response(status, json=fixture(name))


def test_verify_request_and_answer(sandbox):
    calls = sandbox(reply(200, "verify_partial.json"))
    result = tc.verify_location(PHONE, -28.0, 153.4, 2000, None, max_age_s=60)
    assert result == tc.VerifyResult("PARTIAL", 74, datetime(2026, 11, 20, 3, 0, tzinfo=UTC))
    body = json.loads(calls[0].content)
    assert body["area"] == {
        "areaType": "CIRCLE",
        "center": {"latitude": -28.0, "longitude": 153.4},
        "radius": 2000,
    }
    assert body["maxAge"] == 60
    assert calls[0].url.path == tc.VERIFY_PATH


def test_every_call_has_a_timeout(sandbox):
    calls = sandbox(reply(200, "verify_true.json"))
    tc.verify_location(PHONE, -28.0, 153.4, 2000, None)
    assert calls[0].extensions["timeout"]["read"] == tc.TIMEOUT_S


def test_unknown_is_not_treated_as_a_match(sandbox):
    sandbox(reply(200, "verify_unknown.json"))
    assert tc.verify_location(PHONE, -28.0, 153.4, 2000, None) == tc.NetworkUnavailable(
        "UNKNOWN_RESULT"
    )


def test_max_age_refusal_retries_without_max_age(sandbox):
    answers = [
        httpx.Response(422, json=fixture("error_max_age.json")),
        httpx.Response(200, json=fixture("verify_true.json")),
    ]
    calls = sandbox(lambda request: answers.pop(0))
    assert tc.verify_location(PHONE, -28.0, 153.4, 2000, None, max_age_s=60).result == "TRUE"
    assert "maxAge" not in json.loads(calls[1].content)


def test_retrieve_circle(sandbox):
    sandbox(reply(200, "retrieve_circle.json"))
    fix = tc.retrieve_location(PHONE, None)
    assert (fix.lat, fix.lon, fix.radius_m) == (-28.0, 153.4, 800)
    assert fix.last_location_time == datetime(2026, 11, 20, 2, 59, 30, tzinfo=UTC)


def test_retrieve_polygon_becomes_a_circle_that_contains_it(sandbox):
    sandbox(reply(200, "retrieve_polygon.json"))
    fix = tc.retrieve_location(PHONE, None)
    assert fix.area_type == "POLYGON"
    assert (fix.lat, fix.lon) == pytest.approx((-28.01, 153.41))
    for p in fixture("retrieve_polygon.json")["area"]["boundary"]:
        assert tc.haversine_m(fix.lat, fix.lon, p["latitude"], p["longitude"]) <= fix.radius_m + 1


def test_unable_to_locate_is_a_device_problem_not_an_api_error(sandbox):
    sandbox(reply(422, "error_unable_to_locate.json"))
    result = tc.retrieve_location(PHONE, None)
    assert result == tc.NetworkUnavailable("UNABLE_TO_LOCATE")
    assert not result.is_api_error


def test_timeout_returns_instead_of_raising(sandbox):
    def slow(request):
        raise httpx.ReadTimeout("too slow", request=request)

    sandbox(slow)
    result = tc.retrieve_location(PHONE, None)
    assert result == tc.NetworkUnavailable("TIMEOUT")
    assert result.is_api_error


def test_server_error_returns_instead_of_raising(sandbox):
    sandbox(lambda request: httpx.Response(503, text="maintenance"))
    assert tc.verify_location(PHONE, -28.0, 153.4, 2000, None) == tc.NetworkUnavailable("HTTP_503")


def test_garbage_answer_returns_instead_of_raising(sandbox):
    sandbox(lambda request: httpx.Response(200, json={"area": {"areaType": "CIRCLE"}}))
    assert tc.retrieve_location(PHONE, None) == tc.NetworkUnavailable("BAD_RESPONSE")


def test_outages_are_parsed(sandbox):
    sandbox(reply(200, "outages.json"))
    found = tc.outages("3000", None, "Melbourne")
    assert len(found) == 2  # the `current` list only
    first, second = found
    # "2026-05-11 13:00:00 Australia/Melbourne" is UTC+10 in May
    assert first.start == datetime(2026, 5, 11, 3, 0, tzinfo=UTC)
    assert first.end == datetime(2026, 5, 15, 5, 0, tzinfo=UTC)
    assert (first.technology, first.planned, first.cause) == ("4G", True, "Planned Maintenance")
    assert tc.area_contains(first.area, -37.8135, 144.9708)
    assert second.end is None  # ongoing
    assert second.technology == "5G"


def test_outages_need_an_area(sandbox):
    calls = sandbox(reply(200, "outages.json"))
    assert tc.outages(None, None) == tc.NetworkUnavailable("NO_AREA")
    assert calls == []


# --- Loss of Connectivity subscription and Control Center ---------------------


def test_subscription_request(sandbox):
    calls = sandbox(reply(201, "subscription_created.json"))
    sub = tc.subscribe_connectivity(PHONE, "https://example.test/events/connectivity", "s3cret")
    assert sub == "qs15-h556-rt89-1298"
    body = json.loads(calls[0].content)
    assert calls[0].url.path == tc.REACHABILITY_SUBSCRIPTIONS_PATH
    assert body["types"] == [tc.EVENT_DISCONNECTED, tc.EVENT_REACHABLE_DATA]
    assert body["config"]["subscriptionDetail"]["device"] == {"phoneNumber": PHONE}
    assert body["sinkCredential"]["accessToken"] == "s3cret"


def test_subscription_in_mock_mode_makes_no_call():
    assert tc.subscribe_connectivity(PHONE, "https://x.test").startswith("mock-subscription")


@pytest.fixture
def control_center(monkeypatch):
    calls = []

    def install(handler):
        def recording(request):
            calls.append(request)
            return handler(request)

        monkeypatch.setattr(tc, "MODE", "sandbox")
        monkeypatch.setattr(tc, "CC_USER", "fleet-api")
        monkeypatch.setattr(tc, "CC_API_KEY", "key")
        client = httpx.Client(
            base_url="https://cc.test/rws/api",
            auth=("fleet-api", "key"),
            transport=httpx.MockTransport(recording),
        )
        monkeypatch.setattr(tc, "_cc_http", client)
        return calls

    return install


def test_control_center_device_details(control_center):
    calls = control_center(reply(200, "control_center_device.json"))
    details = tc.device_details("8961000000000000001", None)
    assert details == tc.DeviceDetails("356938035643809", "ACTIVATED", "61400000099")
    assert calls[0].url.path == "/rws/api/v1/devices/8961000000000000001"
    assert calls[0].headers["authorization"].startswith("Basic ")
    assert calls[0].extensions["timeout"]["read"] == tc.TIMEOUT_S


def test_control_center_needs_an_iccid_and_credentials(control_center, monkeypatch):
    calls = control_center(reply(200, "control_center_device.json"))
    assert tc.device_details(None, None) == tc.NetworkUnavailable("NO_ICCID")
    monkeypatch.setattr(tc, "CC_API_KEY", "")
    assert tc.device_details("8961", None) == tc.NetworkUnavailable("NOT_CONFIGURED")
    assert calls == []


def test_control_center_unknown_iccid(control_center):
    control_center(lambda request: httpx.Response(404, json={"errorCode": "20000001"}))
    assert tc.device_details("8961", None) == tc.NetworkUnavailable("HTTP_404")


def test_last_exchange_is_recorded_for_the_sandbox_script(sandbox):
    sandbox(reply(422, "error_unable_to_locate.json"))
    tc.retrieve_location(PHONE, None)
    assert tc.last_exchange["status"] == 422
    assert tc.last_exchange["response"]["code"] == "LOCATION_RETRIEVAL.UNABLE_TO_LOCATE"
    assert tc.last_exchange["path"] == tc.RETRIEVE_PATH


# --- Authentication: client credentials -----------------------------------------


@pytest.fixture
def oauth(monkeypatch):
    """Sandbox mode with per-API client credentials instead of a static token."""
    seen = {"token_calls": [], "api_calls": []}

    def handler(request):
        if request.url.path == "/v2/oauth/token":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            seen["token_calls"].append(form)
            token = f"token-for-{form['client_id']}"
            return httpx.Response(200, json={"access_token": token, "expires_in": "3599"})
        seen["api_calls"].append((request.url.path, request.headers["authorization"]))
        return httpx.Response(200, json=fixture("retrieve_circle.json"))

    monkeypatch.setattr(tc, "MODE", "sandbox")
    monkeypatch.setattr(tc, "TOKEN", "")
    monkeypatch.setattr(tc, "TOKENS", {})
    monkeypatch.setattr(tc, "TOKEN_URL", "https://auth.test/v2/oauth/token")
    monkeypatch.setattr(
        tc,
        "CREDENTIALS",
        {
            "LOCATION_RETRIEVAL": ("lr-id", "lr-secret", ""),
            "LOCATION_VERIFICATION": ("lv-id", "lv-secret", "LV_SCOPE"),
        },
    )
    monkeypatch.setattr(tc, "_tokens", {})
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tc, "_http", httpx.Client(base_url="https://t.test", transport=transport))
    return seen


def test_client_credentials_are_exchanged_once_per_api(oauth):
    tc.retrieve_location(PHONE, None)
    tc.retrieve_location(PHONE, None)
    assert len(oauth["token_calls"]) == 1  # cached until it expires
    form = oauth["token_calls"][0]
    assert form["grant_type"] == "client_credentials"
    assert (form["client_id"], form["client_secret"]) == ("lr-id", "lr-secret")
    assert oauth["api_calls"][0][1] == "Bearer token-for-lr-id"


def test_each_api_uses_its_own_credentials_and_scope(oauth):
    tc.retrieve_location(PHONE, None)
    tc.verify_location(PHONE, -28.0, 153.4, 2000, None)
    assert [f["client_id"] for f in oauth["token_calls"]] == ["lr-id", "lv-id"]
    assert oauth["token_calls"][1]["scope"] == "LV_SCOPE"


def test_expired_token_is_renewed(oauth, monkeypatch):
    tc.retrieve_location(PHONE, None)
    token, _ = tc._tokens["LOCATION_RETRIEVAL"]
    monkeypatch.setitem(tc._tokens, "LOCATION_RETRIEVAL", (token, 0.0))  # already expired
    tc.retrieve_location(PHONE, None)
    assert len(oauth["token_calls"]) == 2


def test_api_without_credentials_is_unavailable_not_a_crash(oauth):
    assert tc.outages("2450", None, "Coffs Harbour") == tc.NetworkUnavailable("NO_CREDENTIALS")
    assert oauth["api_calls"] == []


def test_refused_credentials(monkeypatch, oauth):
    def refuse(request):
        return httpx.Response(401, json={"error": "invalid_client"})

    monkeypatch.setattr(tc, "_http", httpx.Client(transport=httpx.MockTransport(refuse)))
    result = tc.retrieve_location(PHONE, None)
    assert result == tc.NetworkUnavailable("AUTH_FAILED")
    assert result.is_api_error
    assert "secret" not in str(tc.last_exchange)


def test_static_token_wins(oauth, monkeypatch):
    monkeypatch.setattr(tc, "TOKEN", "hand-made")
    tc.retrieve_location(PHONE, None)
    assert oauth["token_calls"] == []
    assert oauth["api_calls"][0][1] == "Bearer hand-made"


def test_each_api_can_have_its_own_static_token(oauth, monkeypatch):
    # The TDev console gives a token per API key, so one token may not fit all APIs.
    monkeypatch.setattr(tc, "TOKENS", {"LOCATION_RETRIEVAL": "lr-console"})
    monkeypatch.setattr(tc, "TOKEN", "shared")
    tc.retrieve_location(PHONE, None)
    tc.verify_location(PHONE, -28.0, 153.4, 2000, None)
    assert oauth["token_calls"] == []
    assert [auth for _, auth in oauth["api_calls"]] == ["Bearer lr-console", "Bearer shared"]


def test_api_without_its_own_token_falls_back_on_credentials(oauth, monkeypatch):
    monkeypatch.setattr(tc, "TOKENS", {"NETWORK_AVAILABILITY": "na-console"})
    tc.retrieve_location(PHONE, None)
    assert [f["client_id"] for f in oauth["token_calls"]] == ["lr-id"]
    assert oauth["api_calls"][0][1] == "Bearer token-for-lr-id"


# --- Network Availability as documented on the TDev portal ----------------------


def test_postcode_to_state():
    assert tc.state_for_postcode("3000") == "VIC"
    assert tc.state_for_postcode("2450") == "NSW"
    assert tc.state_for_postcode("2600") == "ACT"
    assert tc.state_for_postcode("4217") == "QLD"
    assert tc.state_for_postcode("abc") is None


def test_outage_request_matches_the_portal(sandbox):
    calls = sandbox(reply(200, "outages.json"))
    found = tc.outages("3000", None, "Melbourne")
    request = calls[0]
    assert request.url.path == "/network-availability/v1/status"
    assert dict(request.url.params) == {"suburb": "Melbourne", "state": "VIC", "postcode": "3000"}
    for header in ("accept", "accept-charset", "content-language", "correlation-id"):
        assert header in request.headers
    assert found[1].end is None  # ongoing outage: end_timestamp is null


def test_each_request_gets_its_own_correlation_id(sandbox):
    calls = sandbox(reply(200, "outages.json"))
    tc.outages("3000", None, "Melbourne")
    tc.outages("3000", None, "Melbourne")
    assert calls[0].headers["correlation-id"] != calls[1].headers["correlation-id"]


def test_outage_times_and_areas():
    assert tc.parse_outage_time("2026-11-20 13:00:00 Australia/Sydney") == datetime(
        2026, 11, 20, 2, 0, tzinfo=UTC
    )  # daylight saving: UTC+11
    assert tc.parse_outage_time("2026-11-20T02:00:00Z") == datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
    assert tc.parse_outage_time("2026-11-20 13:00:00 Mars/Olympus") is None
    square = tc.parse_wkt_area(
        "POLYGON ((153.0 -28.0, 153.1 -28.0, 153.1 -28.1, 153.0 -28.1, 153.0 -28.0))"
    )
    assert tc.area_contains(square, -28.05, 153.05)
    assert not tc.area_contains(square, -28.5, 153.05)
    assert tc.area_contains(square, -28.11, 153.05, margin_m=3000)  # just outside, within margin


def test_outage_lookup_needs_suburb_state_and_postcode(sandbox):
    calls = sandbox(reply(200, "outages.json"))
    assert tc.outages("3000", None) == tc.NetworkUnavailable("NO_AREA")
    assert tc.outages("30000", None, "Melbourne") == tc.NetworkUnavailable("NO_AREA")
    assert calls == []


def test_sandbox_mode_accepts_a_single_api_token(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("TELSTRA_MODE", "sandbox")
    monkeypatch.setenv("TELSTRA_TOKEN", "")
    monkeypatch.setenv("TELSTRA_NETWORK_AVAILABILITY_TOKEN", "na-console")
    for api in ("LOCATION_VERIFICATION", "LOCATION_RETRIEVAL", "NETWORK_AVAILABILITY"):
        monkeypatch.delenv(f"TELSTRA_{api}_CLIENT_ID", raising=False)
    monkeypatch.delenv("TELSTRA_CLIENT_ID", raising=False)
    assert Settings().telstra_tokens == {"NETWORK_AVAILABILITY": "na-console"}
