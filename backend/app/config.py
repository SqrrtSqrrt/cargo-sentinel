"""Central configuration, read once from environment variables.

A `.env` file at the repo root (or in backend/) is loaded automatically if
present. Copy `.env.example` to `.env` to get started. Never commit `.env`.

Environments:
    development  local work, mocked Telstra APIs (default)
    sandbox      local work against the real Telstra TDev sandbox
    demo         the build used for the video and the Melbourne finale
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    _here = Path(__file__).resolve()
    for candidate in (_here.parents[2] / ".env", _here.parents[1] / ".env"):
        if candidate.exists():
            load_dotenv(candidate, override=False)
except ImportError:  # python-dotenv is optional at runtime
    pass

VALID_ENVS = {"development", "sandbox", "demo"}
VALID_MODES = {"mock", "sandbox"}


# The four Telstra APIs. The TDev portal issues one Client ID / Client Secret
# pair per API, read from TELSTRA_<NAME>_CLIENT_ID and TELSTRA_<NAME>_CLIENT_SECRET.
TELSTRA_APIS = (
    "LOCATION_VERIFICATION",
    "LOCATION_RETRIEVAL",
    "NETWORK_AVAILABILITY",
    "LOSS_OF_CONNECTIVITY",
)


# OAuth scope each API needs. Network Availability's comes from its TDev page
# (22 Nov); the others are still to read off their pages (V9).
DEFAULT_SCOPES = {"NETWORK_AVAILABILITY": "iot-naap-network-availability:read"}


def _telstra_credentials() -> dict[str, tuple[str, str, str]]:
    """API name -> (client id, client secret, scope), for the APIs that have a pair.

    TELSTRA_CLIENT_ID / TELSTRA_CLIENT_SECRET, if set, apply to any API without its own.
    """
    shared = (os.getenv("TELSTRA_CLIENT_ID", ""), os.getenv("TELSTRA_CLIENT_SECRET", ""))
    creds = {}
    for api in TELSTRA_APIS:
        client_id = os.getenv(f"TELSTRA_{api}_CLIENT_ID", "") or shared[0]
        secret = os.getenv(f"TELSTRA_{api}_CLIENT_SECRET", "") or shared[1]
        if client_id and secret:
            scope = os.getenv(f"TELSTRA_{api}_SCOPE", "") or DEFAULT_SCOPES.get(api, "")
            creds[api] = (client_id, secret, scope)
    return creds


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    app_env: str = field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))
    cors_origins: list[str] = field(default_factory=lambda: _csv(os.getenv("CORS_ORIGINS", "*")))

    telstra_mode: str = field(
        default_factory=lambda: os.getenv(
            "TELSTRA_MODE", "sandbox" if os.getenv("APP_ENV") == "sandbox" else "mock"
        )
    )
    # Sandbox gateway, from the TDev console (22 Nov). Production keys use
    # https://prod.okapi.ogw.evolve.okapi.telstra.com/mobility/products-api instead.
    telstra_base_url: str = field(
        default_factory=lambda: os.getenv(
            "TELSTRA_BASE_URL",
            "https://prod.okapi.ogw.evolve.okapi.telstra.com/telstradev/v1/sandbox",
        )
    )
    # Either a ready-made bearer token, or client credentials exchanged for one.
    telstra_token: str = field(default_factory=lambda: os.getenv("TELSTRA_TOKEN", ""))
    telstra_credentials: dict = field(default_factory=_telstra_credentials)
    # OIDC token endpoint from the Network Availability TDev page (22 Nov).
    telstra_token_url: str = field(
        default_factory=lambda: os.getenv(
            "TELSTRA_TOKEN_URL",
            "https://prod.okapi.ogw.evolve.okapi.telstra.com/og-network-auth-prod/api/realms/network-auth/protocol/openid-connect/token",
        )
    )
    # Bearer token Telstra must send to POST /events/connectivity (Loss of
    # Connectivity webhook). Required outside mock mode.
    loc_webhook_token: str = field(default_factory=lambda: os.getenv("LOC_WEBHOOK_TOKEN", ""))

    # Action step (app/dispatch.py). Without URLs, notifications stay in the
    # outbox (GET /notifications). Slack incoming webhooks work as they are.
    dispatch_webhook_url: str = field(default_factory=lambda: os.getenv("DISPATCH_WEBHOOK_URL", ""))
    escalation_webhook_url: str = field(
        default_factory=lambda: os.getenv("ESCALATION_WEBHOOK_URL", "")
    )
    dispatch_notify_medium: bool = field(
        default_factory=lambda: (
            os.getenv("DISPATCH_NOTIFY_MEDIUM", "false").lower() in ("1", "true", "yes")
        )
    )
    escalate_after_min: float = field(
        default_factory=lambda: float(os.getenv("ESCALATE_AFTER_MIN", "5"))
    )

    # Cisco Control Center (SIM and device details). Optional: without
    # credentials the IMEI and SIM status checks are skipped in sandbox mode.
    control_center_base_url: str = field(
        default_factory=lambda: os.getenv(
            "CONTROL_CENTER_BASE_URL", "https://rws-jpotest.jasper.com/rws/api"
        )
    )
    control_center_user: str = field(default_factory=lambda: os.getenv("CONTROL_CENTER_USER", ""))
    control_center_api_key: str = field(
        default_factory=lambda: os.getenv("CONTROL_CENTER_API_KEY", "")
    )

    # Master secret the per-truck report signing keys are derived from. Empty
    # means reports are not signed (development). See app/fleet.py.
    report_signing_secret: str = field(
        default_factory=lambda: os.getenv("REPORT_SIGNING_SECRET", "")
    )

    anthropic_api_key: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    anthropic_model: str = field(
        default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    )
    # AI investigator (app/investigator.py): "auto" uses Claude when ANTHROPIC_API_KEY
    # is set and the offline playbook otherwise; "llm", "playbook" or "off" to force.
    investigator_engine: str = field(
        default_factory=lambda: os.getenv("INVESTIGATOR_ENGINE", "auto")
    )

    def __post_init__(self) -> None:
        if self.app_env not in VALID_ENVS:
            raise ValueError(f"APP_ENV must be one of {sorted(VALID_ENVS)}, got {self.app_env!r}")
        if self.telstra_mode not in VALID_MODES:
            raise ValueError(
                f"TELSTRA_MODE must be one of {sorted(VALID_MODES)}, got {self.telstra_mode!r}"
            )
        if self.telstra_mode == "sandbox" and not (self.telstra_token or self.telstra_credentials):
            raise ValueError(
                "TELSTRA_MODE=sandbox needs TELSTRA_TOKEN, or TELSTRA_<API>_CLIENT_ID and "
                "TELSTRA_<API>_CLIENT_SECRET (see .env.example)"
            )


settings = Settings()
