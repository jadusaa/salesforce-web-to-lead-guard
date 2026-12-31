"""Live Salesforce client: OAuth2 (client_credentials default, refresh_token optional
fallback), REST Describe, Lead create, and the classic Web-to-Lead servlet.
All URLs come from Settings so the same code runs against login.salesforce.com or the
local mock server in tests."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from .config import AUTH_CLIENT_CREDENTIALS, AUTH_REFRESH_TOKEN, Settings

TOKEN_PATH = "/services/oauth2/token"
SUPPORTED_AUTH_MODES = (AUTH_CLIENT_CREDENTIALS, AUTH_REFRESH_TOKEN)


class SalesforceError(Exception):
    def __init__(self, message: str, status: Optional[int] = None, retryable: bool = False,
                 body: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.body = body


def _is_retryable(status: int) -> bool:
    return status == 429 or status >= 500


class SalesforceClient:
    def __init__(self, settings: Settings, http: Optional[httpx.Client] = None):
        self.settings = settings
        self._http = http or httpx.Client(timeout=settings.request_timeout)
        self._access_token: Optional[str] = None
        self._instance_url: Optional[str] = None
        self.grant_used: Optional[str] = None

    # ---------- auth (OAuth 2.0) ----------
    def _grants_to_try(self) -> List[str]:
        mode = (self.settings.sf_auth_mode or AUTH_CLIENT_CREDENTIALS).strip().lower()
        if mode not in SUPPORTED_AUTH_MODES:
            raise SalesforceError(
                f"unsupported SF_AUTH_MODE {mode!r}; use one of {', '.join(SUPPORTED_AUTH_MODES)}")
        grants = [mode]
        # refresh_token is an automatic fallback whenever it is configured
        if mode == AUTH_CLIENT_CREDENTIALS and self.settings.sf_refresh_token:
            grants.append(AUTH_REFRESH_TOKEN)
        if self.grant_used and self.grant_used in grants:
            # remember the grant that worked so a 401 refresh does not repeat a failed one
            grants = [self.grant_used] + [g for g in grants if g != self.grant_used]
        return grants

    def _token_form(self, grant: str) -> Dict[str, str]:
        s = self.settings
        if grant == AUTH_CLIENT_CREDENTIALS:
            data = {
                "grant_type": "client_credentials",
                "client_id": s.sf_client_id,
                "client_secret": s.sf_client_secret,
            }
        elif grant == AUTH_REFRESH_TOKEN:
            if not s.sf_refresh_token:
                raise SalesforceError(
                    "SF_AUTH_MODE=refresh_token requires SF_REFRESH_TOKEN "
                    "(issue one once via an authorization-code flow)")
            data = {
                "grant_type": "refresh_token",
                "client_id": s.sf_client_id,
                "client_secret": s.sf_client_secret,
                "refresh_token": s.sf_refresh_token,
            }
        else:  # pragma: no cover - guarded by _grants_to_try
            raise SalesforceError(f"unsupported grant {grant!r}")
        if s.sf_scope:
            data["scope"] = s.sf_scope
        return data

    def _post_token(self, grant: str) -> Dict[str, str]:
        s = self.settings
        url = s.sf_login_url.rstrip("/") + TOKEN_PATH
        try:
            r = self._http.post(url, data=self._token_form(grant))
        except httpx.HTTPError as exc:
            raise SalesforceError(f"oauth {grant} token request failed: {exc}", retryable=True) from exc
        if r.status_code != 200:
            raise SalesforceError(
                f"oauth {grant} error HTTP {r.status_code}: {r.text[:200]}",
                status=r.status_code, body=r.text, retryable=_is_retryable(r.status_code))
        j = r.json()
        if not j.get("access_token"):
            raise SalesforceError(f"oauth {grant} response has no access_token")
        self._access_token = j["access_token"]
        # client_credentials always returns instance_url; refresh_token responses do too,
        # but fall back to SF_INSTANCE_URL / login URL if an org omits it.
        self._instance_url = (j.get("instance_url") or s.sf_instance_url or s.sf_login_url).rstrip("/")
        self.grant_used = grant
        return {"access_token": self._access_token, "instance_url": self._instance_url, "grant": grant}

    def _token(self) -> Dict[str, str]:
        if self._access_token and self._instance_url:
            return {"access_token": self._access_token, "instance_url": self._instance_url,
                    "grant": self.grant_used or ""}
        errors: List[str] = []
        for grant in self._grants_to_try():
            try:
                return self._post_token(grant)
            except SalesforceError as exc:
                errors.append(str(exc))
                continue
        raise SalesforceError("oauth token failed: " + " | ".join(errors))

    def _auth_headers(self) -> Dict[str, str]:
        t = self._token()
        return {"Authorization": f"Bearer {t['access_token']}", "Accept": "application/json"}

    def _api_url(self, path: str) -> str:
        return f"{self._token()['instance_url']}/services/data/{self.settings.sf_api_version}{path}"

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """API request with one transparent re-auth on 401 (expired or revoked token)."""
        last: Optional[httpx.Response] = None
        for attempt in (0, 1):
            headers = self._auth_headers()
            url = self._api_url(path)
            try:
                r = self._http.request(method, url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise SalesforceError(f"{method} {path} failed: {exc}", retryable=True) from exc
            if r.status_code == 401 and attempt == 0:
                self._access_token = None  # force a fresh token (client_credentials or refresh_token)
                last = r
                continue
            return r
        return last  # type: ignore[return-value]

    # ---------- describe ----------
    def describe_lead(self) -> Dict[str, Any]:
        r = self._request("GET", "/sobjects/Lead/describe")
        if r.status_code != 200:
            raise SalesforceError(f"describe error HTTP {r.status_code}: {r.text[:200]}",
                                  status=r.status_code, body=r.text, retryable=_is_retryable(r.status_code))
        return r.json()

    # ---------- lead create (REST) ----------
    def create_lead(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        r = self._request("POST", "/sobjects/Lead", json=fields)
        if r.status_code not in (200, 201):
            raise SalesforceError(f"lead create HTTP {r.status_code}: {r.text[:300]}",
                                  status=r.status_code, retryable=_is_retryable(r.status_code),
                                  body=r.text)
        return r.json() if r.content else {}

    # ---------- Web-to-Lead servlet ----------
    def webtolead_url(self) -> str:
        if self.settings.sf_webtolead_url:
            return self.settings.sf_webtolead_url
        return f"{self._token()['instance_url']}/servlet.WebToLead"

    def post_webtolead(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        """Post to the classic Web-to-Lead servlet. Accepts the same SF API field names
        (FirstName, LastName, ...) and converts them to the servlet's snake_case names."""
        mapping = {
            "FirstName": "first_name", "LastName": "last_name", "Company": "company",
            "Email": "email", "Phone": "phone", "Country": "country", "State": "state",
            "Industry": "industry", "LeadSource": "lead_source", "City": "city",
            "Street": "street", "PostalCode": "zip", "Description": "description",
        }
        data = {mapping.get(k, k): v for k, v in fields.items() if v not in (None, "")}
        if self.settings.sf_org_id:
            data["oid"] = self.settings.sf_org_id
        try:
            r = self._http.post(self.webtolead_url(), data=data)
        except httpx.HTTPError as exc:
            raise SalesforceError(f"web-to-lead post failed: {exc}", retryable=True) from exc
        if r.status_code not in (200, 201):
            raise SalesforceError(f"web-to-lead HTTP {r.status_code}: {r.text[:300]}",
                                  status=r.status_code, retryable=_is_retryable(r.status_code),
                                  body=r.text)
        return {"id": None, "channel": "webtolead", "http_status": r.status_code}
