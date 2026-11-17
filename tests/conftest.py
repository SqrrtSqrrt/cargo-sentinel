import os

# Tests always run offline against the mocked Telstra APIs.
os.environ["APP_ENV"] = "development"
os.environ["TELSTRA_MODE"] = "mock"
os.environ["ANTHROPIC_API_KEY"] = ""

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture
def client():
    with TestClient(app) as c:
        c.post("/reset")
        yield c


def make_position(**overrides):
    pos = {
        "truck_id": "TRK-TEST",
        "device_phone": "+61400000099",
        "timestamp": "2026-11-20T03:00:00+00:00",
        "connected": True,
        "lat": -28.0,
        "lon": 153.4,
        "postcode": "4217",
        "_mock": {"network_lat": -28.0, "network_lon": 153.4, "outage_in_area": False},
    }
    pos.update(overrides)
    return pos
