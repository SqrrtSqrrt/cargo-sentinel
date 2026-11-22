"""Thin wrapper around the four Telstra IoT Fest APIs.

Two modes, picked with the TELSTRA_MODE environment variable:

- "mock" (default): no network calls. Answers are built from the `_mock`
  block the simulator attaches to each position, so the whole demo runs
  offline. The mock follows the CAMARA rules for TRUE / PARTIAL / FALSE, so
  the detection logic is tested against the same geometry as the real API.
- "sandbox": real calls to the Telstra TDev sandbox.

No function here raises on a network or API problem. Each one returns a
result or `NetworkUnavailable(reason)`, so a Telstra error can never crash
the ingestion of a report.

What is known and what is assumed (docs/sandbox-checklist.md has the list):
- Known: request and response shapes follow the CAMARA Device Location specs
  (CIRCLE or POLYGON areas, lastLocationTime, maxAge, 422 error codes).
- Not verified yet: Telstra's exact paths and versions (V1), whether
  verification still answers UNKNOWN or returns 422 UNABLE_TO_LOCATE (V2),
  the minimum radius (V3) and the Network Availability response format (V7).
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from .config import settings

MODE = settings.telstra_mode
BASE_URL = settings.telstra_base_url
TOKEN = settings.telstra_token
CREDENTIALS = settings.telstra_credentials
TOKEN_URL = settings.telstra_token_url
TIMEOUT_S = 10

# TODO(V1): confirm paths and versions against the sandbox curl commands.
VERIFY_PATH = "/location-verification/v1/verify"
RETRIEVE_PATH = "/location-retrieval/v0/retrieve"
# From the TDev portal (22 Nov): GET /network-availability/v1/status?suburb=&state=&postcode=
OUTAGES_PATH = "/network-availability/v1/status"
NETWORK_AVAILABILITY_HEALTH_PATH = "/network-availability/v1/health-check"
# TODO(V1, V8): Loss of Connectivity, assumed to be CAMARA Device Reachability Status.
REACHABILITY_SUBSCRIPTIONS_PATH = "/device-reachability-status-subscriptions/v0/subscriptions"
EVENT_PREFIX = "org.camaraproject.device-reachability-status-subscriptions.v0."
EVENT_DISCONNECTED = EVENT_PREFIX + "reachability-disconnected"
EVENT_REACHABLE_DATA = EVENT_PREFIX + "reachability-data"
EVENT_REACHABLE_SMS = EVENT_PREFIX + "reachability-sms"

# Cisco Control Center (Telstra Control Centre). TODO(V12): Telstra's base URL,
# API version and credentials. Cisco documents GET /v1/devices/{iccid}.
CC_BASE_URL = settings.control_center_base_url
CC_USER = settings.control_center_user
CC_API_KEY = settings.control_center_api_key
CC_DEVICE_PATH = "/v1/devices/{iccid}"

# Mock mode: network accuracy used when the simulator does not give one.
MOCK_DEFAULT_RADIUS_M = 1500

# Reasons that mean our side or Telstra's platform failed, not the device.
_API_ERROR_REASONS = {"TIMEOUT", "NETWORK_ERROR", "BAD_RESPONSE", "AUTH_FAILED", "NO_CREDENTIALS"}


@dataclass(frozen=True)
class NetworkPosition:
    """Where the network places the device: a circle and the time of the fix."""

    lat: float
    lon: float
    radius_m: float
    last_location_time: datetime | None = None
    area_type: str = "CIRCLE"


@dataclass(frozen=True)
class VerifyResult:
    """A Location Verification answer: "TRUE", "FALSE" or "PARTIAL"."""

    result: str
    match_rate: int | None = None
    last_location_time: datetime | None = None


@dataclass(frozen=True)
class DeviceDetails:
    """What Control Center knows about a SIM: the device it is in and its state."""

    imei: str | None
    status: str | None
    msisdn: str | None = None


@dataclass(frozen=True)
class Outage:
    start: datetime | None = None
    end: datetime | None = None


@dataclass(frozen=True)
class NetworkUnavailable:
    """The network gave no usable answer.

    `reason` is the CAMARA error code without its API prefix (for example
    UNABLE_TO_LOCATE), or TIMEOUT, NETWORK_ERROR, BAD_RESPONSE, HTTP_<status>,
    UNKNOWN_RESULT (verification answered UNKNOWN), NO_AREA, NO_ICCID,
    NOT_CONFIGURED or NO_MOCK_DATA.
    """

    reason: str

    @property
    def is_api_error(self) -> bool:
        return self.reason in _API_ERROR_REASONS or self.reason.startswith("HTTP_")


# --- Geometry -----------------------------------------------------------------


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def circle_overlap_m2(d: float, r1: float, r2: float) -> float:
    """Area shared by two circles of radius r1 and r2 whose centres are d apart."""
    if d >= r1 + r2:
        return 0.0
    if d <= abs(r1 - r2):
        return math.pi * min(r1, r2) ** 2
    a = r1 * r1 * math.acos((d * d + r1 * r1 - r2 * r2) / (2 * d * r1))
    b = r2 * r2 * math.acos((d * d + r2 * r2 - r1 * r1) / (2 * d * r2))
    c = 0.5 * math.sqrt((-d + r1 + r2) * (d + r1 - r2) * (d - r1 + r2) * (d + r1 + r2))
    return a + b - c


def camara_verification(d: float, network_r: float, request_r: float) -> tuple[str, int | None]:
    """What CAMARA Location Verification answers, given the geometry.

    The network area is a circle of radius `network_r` whose centre is `d`
    metres from the centre of the requested circle of radius `request_r`.
    TRUE: the network area is fully inside the request. FALSE: no overlap.
    PARTIAL otherwise, with matchRate = share of the network area covered.
    """
    if d + network_r <= request_r:
        return "TRUE", None
    if d >= request_r + network_r:
        return "FALSE", None
    rate = 100 * circle_overlap_m2(d, request_r, network_r) / (math.pi * network_r**2)
    return "PARTIAL", min(99, max(1, round(rate)))


def parse_time(value: object) -> datetime | None:
    """Parse an ISO 8601 timestamp. Naive times are taken as UTC."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# --- HTTP ---------------------------------------------------------------------

_http: httpx.Client | None = None
_cc_http: httpx.Client | None = None

# The last request and its answer, for scripts/sandbox_check.py (V1-V12).
last_exchange: dict = {}


def _client() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_S)
    return _http


def _cc_client() -> httpx.Client:
    global _cc_http
    if _cc_http is None:
        # Control Center authenticates with HTTP Basic: user name and API key.
        _cc_http = httpx.Client(base_url=CC_BASE_URL, auth=(CC_USER, CC_API_KEY), timeout=TIMEOUT_S)
    return _cc_http


# api name -> (access token, monotonic time it expires)
_tokens: dict[str, tuple[str, float]] = {}


def _token(api: str) -> str | NetworkUnavailable:
    """A bearer token for one of config.TELSTRA_APIS.

    TELSTRA_TOKEN wins if set. Otherwise the API's client credentials are
    exchanged (OAuth 2 client credentials grant) and the token is reused until
    a minute before it expires. Neither secrets nor tokens are ever recorded.
    """
    if TOKEN:
        return TOKEN
    cached = _tokens.get(api)
    if cached and time.monotonic() < cached[1]:
        return cached[0]
    creds = CREDENTIALS.get(api)
    if not creds:
        return NetworkUnavailable("NO_CREDENTIALS")
    client_id, secret, scope = creds
    form = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
    if scope:
        form["scope"] = scope
    try:
        r = _client().post(TOKEN_URL, data=form, timeout=TIMEOUT_S)
        body = r.json() if r.status_code < 400 else {}
    except (httpx.HTTPError, ValueError):
        return NetworkUnavailable("AUTH_FAILED")
    token = body.get("access_token") if isinstance(body, dict) else None
    if not token:
        return NetworkUnavailable("AUTH_FAILED")
    try:
        lifetime = float(body.get("expires_in", 3600))
    except (TypeError, ValueError):
        lifetime = 3600.0
    _tokens[api] = (token, time.monotonic() + max(lifetime - 60, 0))
    return token


def _request(
    method: str,
    path: str,
    client: httpx.Client | None = None,
    api: str = "LOCATION_VERIFICATION",
    **kwargs,
) -> dict | list | NetworkUnavailable:
    """Call a Telstra API (or Control Center with its own `client`)."""
    if client is None:
        token = _token(api)
        if isinstance(token, NetworkUnavailable):
            last_exchange.clear()
            last_exchange.update(method=method, path=path, error=token.reason)
            return token
        client = _client()
        # Headers the TDev portal lists; a new Correlation-Id per request eases tracing.
        kwargs["headers"] = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Accept-Charset": "utf-8",
            "Content-Language": "en-au",
            "Content-Type": "application/json",
            "Correlation-Id": str(uuid.uuid4()),
        }
    last_exchange.clear()
    last_exchange.update(method=method, path=path, request=kwargs.get("json"))
    started = time.monotonic()
    try:
        r = client.request(method, path, timeout=TIMEOUT_S, **kwargs)
    except httpx.TimeoutException:
        last_exchange["error"] = "TIMEOUT"
        return NetworkUnavailable("TIMEOUT")
    except httpx.HTTPError as exc:
        last_exchange["error"] = type(exc).__name__
        return NetworkUnavailable("NETWORK_ERROR")
    last_exchange.update(
        status=r.status_code, elapsed_ms=round((time.monotonic() - started) * 1000)
    )
    try:
        last_exchange["response"] = r.json()
    except ValueError:
        last_exchange["response"] = r.text[:2000]
    if r.status_code >= 400:
        return NetworkUnavailable(_error_reason(r))
    try:
        return r.json()
    except ValueError:
        return NetworkUnavailable("BAD_RESPONSE")


def _error_reason(r: httpx.Response) -> str:
    """CAMARA errors look like {"status": 422, "code": "LOCATION_RETRIEVAL.UNABLE_TO_LOCATE"}."""
    code = ""
    try:
        body = r.json()
        if isinstance(body, dict):
            code = str(body.get("code", ""))
    except ValueError:
        pass
    suffix = code.rsplit(".", 1)[-1]
    if r.status_code == 422 and suffix:
        return suffix
    return f"HTTP_{r.status_code}"


# --- Mock ---------------------------------------------------------------------


def _mock_position(mock: dict | None) -> NetworkPosition | NetworkUnavailable:
    if not mock or "network_lat" not in mock:
        return NetworkUnavailable("NO_MOCK_DATA")
    if mock.get("unable_to_locate"):
        return NetworkUnavailable("UNABLE_TO_LOCATE")
    return NetworkPosition(
        mock["network_lat"],
        mock["network_lon"],
        float(mock.get("network_radius_m", MOCK_DEFAULT_RADIUS_M)),
        parse_time(mock.get("location_time")),
    )


# --- Location Verification ----------------------------------------------------


def verify_location(
    phone: str,
    lat: float,
    lon: float,
    radius_m: float,
    mock: dict | None,
    max_age_s: int | None = None,
) -> VerifyResult | NetworkUnavailable:
    """Is the device inside a circle of `radius_m` around (lat, lon)?"""
    if MODE == "mock":
        pos = _mock_position(mock)
        if isinstance(pos, NetworkUnavailable):
            return pos
        d = haversine_m(lat, lon, pos.lat, pos.lon)
        result, rate = camara_verification(d, pos.radius_m, radius_m)
        return VerifyResult(result, rate, pos.last_location_time)

    body: dict = {
        "device": {"phoneNumber": phone},
        "area": {
            "areaType": "CIRCLE",
            "center": {"latitude": lat, "longitude": lon},
            "radius": round(radius_m),
        },
    }
    if max_age_s is not None:
        body["maxAge"] = max_age_s
    data = _request("POST", VERIFY_PATH, api="LOCATION_VERIFICATION", json=body)
    if isinstance(data, NetworkUnavailable):
        if data.reason == "UNABLE_TO_FULFILL_MAX_AGE" and max_age_s is not None:
            # No fix that fresh: take any age, the caller checks lastLocationTime.
            return verify_location(phone, lat, lon, radius_m, mock, None)
        return data
    if not isinstance(data, dict):
        return NetworkUnavailable("BAD_RESPONSE")
    result = data.get("verificationResult")
    if result == "UNKNOWN":  # older spec versions; current CAMARA returns 422 instead (V2)
        return NetworkUnavailable("UNKNOWN_RESULT")
    if result not in ("TRUE", "FALSE", "PARTIAL"):
        return NetworkUnavailable("BAD_RESPONSE")
    rate = data.get("matchRate")
    return VerifyResult(
        result,
        rate if isinstance(rate, int) else None,
        parse_time(data.get("lastLocationTime")),
    )


# --- Location Retrieval -------------------------------------------------------


def retrieve_location(
    phone: str, mock: dict | None, max_age_s: int | None = 60
) -> NetworkPosition | NetworkUnavailable:
    """Where does the network think the device is? `max_age_s=None` takes any age."""
    if MODE == "mock":
        return _mock_position(mock)

    body: dict = {"device": {"phoneNumber": phone}}
    if max_age_s is not None:
        body["maxAge"] = max_age_s
    data = _request("POST", RETRIEVE_PATH, api="LOCATION_RETRIEVAL", json=body)
    if isinstance(data, NetworkUnavailable):
        if data.reason == "UNABLE_TO_FULFILL_MAX_AGE" and max_age_s is not None:
            return retrieve_location(phone, mock, None)
        return data
    return parse_area(data)


def parse_area(data: object) -> NetworkPosition | NetworkUnavailable:
    """Turn a CAMARA Location Retrieval response into a circle.

    A POLYGON becomes the circle centred on its vertices' mean that reaches
    the farthest vertex, which always contains the polygon.
    """
    if not isinstance(data, dict):
        return NetworkUnavailable("BAD_RESPONSE")
    area = data.get("area") or {}
    when = parse_time(data.get("lastLocationTime"))
    try:
        if area.get("areaType") == "POLYGON":
            points = [(float(p["latitude"]), float(p["longitude"])) for p in area["boundary"]]
            if len(points) < 3:
                return NetworkUnavailable("BAD_RESPONSE")
            lat = sum(p[0] for p in points) / len(points)
            lon = sum(p[1] for p in points) / len(points)
            radius = max(haversine_m(lat, lon, p[0], p[1]) for p in points)
            return NetworkPosition(lat, lon, radius, when, "POLYGON")
        centre = area["center"]
        return NetworkPosition(
            float(centre["latitude"]), float(centre["longitude"]), float(area["radius"]), when
        )
    except (KeyError, TypeError, ValueError):
        return NetworkUnavailable("BAD_RESPONSE")


# --- Network Availability -----------------------------------------------------

# The portal says `end_timestamp` is null while an outage is ongoing. The rest of
# the response shape is not documented yet (V7), hence the tolerant parsing.
_START_KEYS = ("start_timestamp", "startTime", "start", "startDate", "start_time")
_END_KEYS = (
    "end_timestamp",
    "endTime",
    "end",
    "endDate",
    "estimatedEndTime",
    "estimatedRestorationTime",
)
_LIST_KEYS = ("outages", "data", "items", "results", "status")

# Australian postcode ranges -> state, as the API takes `state` (QLD, NSW, ...).
_POSTCODE_STATES = (
    (200, 299, "ACT"),
    (800, 999, "OT"),  # Northern Territory: the API's enum has no NT (to check, V7)
    (1000, 2599, "NSW"),
    (2600, 2618, "ACT"),
    (2619, 2899, "NSW"),
    (2900, 2920, "ACT"),
    (2921, 2999, "NSW"),
    (3000, 3999, "VIC"),
    (4000, 4999, "QLD"),
    (5000, 5999, "SA"),
    (6000, 6999, "WA"),
    (7000, 7999, "TAS"),
    (8000, 8999, "VIC"),
    (9000, 9999, "QLD"),
)


def state_for_postcode(postcode: str | None) -> str | None:
    if not postcode or not postcode.isdigit():
        return None
    number = int(postcode)
    for low, high, state in _POSTCODE_STATES:
        if low <= number <= high:
            return state
    return None


def outages(postcode: str | None, mock: dict | None) -> list[Outage] | NetworkUnavailable:
    """Planned or unplanned Telstra outages in this area right now."""
    if MODE == "mock":
        if mock and mock.get("outage_in_area"):
            return [
                Outage(parse_time(mock.get("outage_start")), parse_time(mock.get("outage_end")))
            ]
        return []

    if not postcode:
        return NetworkUnavailable("NO_AREA")
    params = {"postcode": postcode}
    state = state_for_postcode(postcode)
    if state:
        params["state"] = state
    data = _request("GET", OUTAGES_PATH, api="NETWORK_AVAILABILITY", params=params)
    if isinstance(data, NetworkUnavailable):
        return data
    items = data
    if isinstance(data, dict):
        items = next((data[k] for k in _LIST_KEYS if isinstance(data.get(k), list)), [])
    if not isinstance(items, list):
        return NetworkUnavailable("BAD_RESPONSE")
    return [
        Outage(_first_time(item, _START_KEYS), _first_time(item, _END_KEYS))
        for item in items
        if isinstance(item, dict)
    ]


def network_availability_health() -> dict | list | NetworkUnavailable:
    """GET /network-availability/v1/health-check (the portal says no auth; it asks for one)."""
    return _request("GET", NETWORK_AVAILABILITY_HEALTH_PATH, api="NETWORK_AVAILABILITY")


def _first_time(item: dict, keys: tuple[str, ...]) -> datetime | None:
    for key in keys:
        if key in item:
            return parse_time(item[key])
    return None


def outage_in_area(postcode: str | None, mock: dict | None) -> bool:
    """Shortcut: is any outage reported for this area?"""
    found = outages(postcode, mock)
    return isinstance(found, list) and len(found) > 0


# --- Loss of Connectivity -----------------------------------------------------
# The network pushes an event to POST /events/connectivity when a device drops
# off (or becomes reachable again). Assumed to follow CAMARA Device Reachability
# Status Subscriptions (V8): CloudEvents of type EVENT_DISCONNECTED and
# EVENT_REACHABLE_DATA. How fast Telstra raises the event is unknown; 3GPP
# defaults alone can take close to an hour, hence the watchdog in rules.py.
# The simulator can also send `connected: false` reports, handled the same way.


def subscribe_connectivity(
    phone: str, sink_url: str, sink_token: str | None = None, days: int = 30
) -> str | NetworkUnavailable:
    """Ask the network to push connectivity events for `phone` to `sink_url`.

    Returns the subscription id. `sink_token` is sent back by the network as a
    bearer token on every event, so the webhook can tell real events from fakes.
    """
    if MODE == "mock":
        return f"mock-subscription-{phone}"
    expires = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    body: dict = {
        "protocol": "HTTP",
        "sink": sink_url,
        "types": [EVENT_DISCONNECTED, EVENT_REACHABLE_DATA],
        "config": {
            "subscriptionDetail": {"device": {"phoneNumber": phone}},
            "subscriptionExpireTime": expires,
        },
    }
    if sink_token:
        # TODO(V8): sinkCredential shape taken from CAMARA commonalities, unverified here.
        body["sinkCredential"] = {
            "credentialType": "ACCESSTOKEN",
            "accessToken": sink_token,
            "accessTokenType": "bearer",
            "accessTokenExpiresUtc": expires,
        }
    data = _request("POST", REACHABILITY_SUBSCRIPTIONS_PATH, api="LOSS_OF_CONNECTIVITY", json=body)
    if isinstance(data, NetworkUnavailable):
        return data
    sub_id = data.get("id") if isinstance(data, dict) else None
    return str(sub_id) if sub_id else NetworkUnavailable("BAD_RESPONSE")


# --- Cisco Control Center -------------------------------------------------------


def device_details(iccid: str | None, mock: dict | None) -> DeviceDetails | NetworkUnavailable:
    """The IMEI of the device the SIM is in, and the SIM's status, from Control Center.

    A changed IMEI means the SIM was moved to another device: GPS and network
    would both follow the SIM, so this is the only way to see it.
    """
    if MODE == "mock":
        if not mock or ("imei" not in mock and "sim_status" not in mock):
            return NetworkUnavailable("NO_MOCK_DATA")
        return DeviceDetails(mock.get("imei"), mock.get("sim_status", "ACTIVATED"))
    if not iccid:
        return NetworkUnavailable("NO_ICCID")
    if not (CC_USER and CC_API_KEY):
        return NetworkUnavailable("NOT_CONFIGURED")
    data = _request("GET", CC_DEVICE_PATH.format(iccid=iccid), client=_cc_client())
    if isinstance(data, NetworkUnavailable):
        return data
    if not isinstance(data, dict):
        return NetworkUnavailable("BAD_RESPONSE")
    return DeviceDetails(data.get("imei") or None, data.get("status"), data.get("msisdn"))
