"""Application settings. Everything is env-driven so the same code runs against a
Developer Edition org, a client sandbox, or the local mock Salesforce in tests.

Auth: OAuth 2.0 client_credentials is the default (server-to-server, no user password).
A refresh_token grant can be selected explicitly (SF_AUTH_MODE=refresh_token) or used
automatically as a fallback when client_credentials fails (SF_REFRESH_TOKEN set).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

AUTH_CLIENT_CREDENTIALS = "client_credentials"
AUTH_REFRESH_TOKEN = "refresh_token"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    # --- Salesforce OAuth ---
    sf_login_url: str = "https://login.salesforce.com"
    # External Client App / Connected App consumer key + secret
    sf_client_id: str = ""
    sf_client_secret: str = ""
    # "client_credentials" (default) or "refresh_token"
    sf_auth_mode: str = AUTH_CLIENT_CREDENTIALS
    # Optional refresh token: used when sf_auth_mode=refresh_token, or as a fallback
    # when client_credentials fails (e.g. invalid_grant / flow disabled).
    sf_refresh_token: str = ""
    # Optional OAuth scope string for the token request (usually left blank).
    sf_scope: str = ""
    # Optional instance URL override, used only if the token response omits instance_url
    # (e.g. some refresh_token responses). e.g. https://yourorg.my.salesforce.com
    sf_instance_url: str = ""
    sf_api_version: str = "v61.0"

    # --- Lead delivery transport: "rest" (Lead API) or "webtolead" (servlet.WebToLead) ---
    sf_transport: str = "rest"
    sf_webtolead_url: str = ""          # default: {instance_url}/servlet.WebToLead
    sf_org_id: str = ""                 # Web-to-Lead "oid" for the org
    sf_lead_source: str = "Web"

    # --- Local storage / alerts ---
    data_dir: Path = ROOT / "data"
    drift_webhook_url: str = ""
    dead_letter_webhook_url: str = ""
    max_attempts: int = 3
    retry_backoff_base: float = 0.2
    request_timeout: float = 15.0
    weekly_window_days: int = 7

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sf_auth_mode = (self.sf_auth_mode or AUTH_CLIENT_CREDENTIALS).strip().lower()

    @property
    def schema_dir(self) -> Path:
        return self.data_dir / "schema"

    @property
    def versions_dir(self) -> Path:
        return self.schema_dir / "versions"

    @property
    def latest_path(self) -> Path:
        return self.schema_dir / "latest.json"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "guard.sqlite3"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            sf_login_url=_env("SF_LOGIN_URL", "https://login.salesforce.com"),
            sf_client_id=_env("SF_CLIENT_ID"),
            sf_client_secret=_env("SF_CLIENT_SECRET"),
            sf_auth_mode=_env("SF_AUTH_MODE", AUTH_CLIENT_CREDENTIALS) or AUTH_CLIENT_CREDENTIALS,
            sf_refresh_token=_env("SF_REFRESH_TOKEN"),
            sf_scope=_env("SF_SCOPE"),
            sf_instance_url=_env("SF_INSTANCE_URL"),
            sf_api_version=_env("SF_API_VERSION", "v61.0"),
            sf_transport=_env("SF_TRANSPORT", "rest") or "rest",
            sf_webtolead_url=_env("SF_WEBTOLEAD_URL"),
            sf_org_id=_env("SF_ORG_ID"),
            sf_lead_source=_env("SF_LEAD_SOURCE", "Web") or "Web",
            data_dir=Path(_env("GUARD_DATA_DIR", str(ROOT / "data"))),
            drift_webhook_url=_env("DRIFT_WEBHOOK_URL"),
            dead_letter_webhook_url=_env("DEAD_LETTER_WEBHOOK_URL"),
            max_attempts=int(_env("MAX_DELIVERY_ATTEMPTS", "3") or "3"),
            retry_backoff_base=float(_env("RETRY_BACKOFF_BASE", "0.2") or "0.2"),
            request_timeout=float(_env("SF_REQUEST_TIMEOUT", "15") or "15"),
            weekly_window_days=int(_env("WEEKLY_WINDOW_DAYS", "7") or "7"),
        )
