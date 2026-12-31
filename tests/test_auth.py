"""OAuth2: client_credentials is the default; 401 triggers a fresh token;
refresh_token works as an explicit mode and as an automatic fallback."""
import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.picklist_sync import run_sync
from app.salesforce_client import SalesforceClient
from conftest import make_settings


def payload(**over):
    p = {
        "first_name": "Dana", "last_name": "Reyes", "company": "Northwind Labs",
        "email": "dana.reyes@northwindlabs.com", "phone": "+1 415 555 0199",
        "country": "US", "state": "NY", "industry": "Software",
    }
    p.update(over)
    return p


def state(base):
    return httpx.get(base + "/_state").json()


def grants(base):
    return [g["grant_type"] for g in state(base)["token_grants"]]


def test_client_credentials_is_the_default_grant(settings, mock_sf_url):
    out = run_sync(SalesforceClient(settings), settings)
    assert out["version"] == 1
    g = state(mock_sf_url)["token_grants"]
    assert len(g) == 1
    assert g[0]["grant_type"] == "client_credentials"
    assert g[0]["client_id"] == "test-client"
    assert g[0]["has_refresh_token"] is False


def test_scope_is_sent_when_configured(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_scope="api")
    run_sync(SalesforceClient(settings), settings)
    g = state(mock_sf_url)["token_grants"][0]
    assert g["scope"] == "api"


def test_401_triggers_fresh_client_credentials_token(client, mock_sf_url):
    client.post("/sync")  # token #1
    httpx.post(mock_sf_url + "/_expire_tokens")  # bearer #1 is now rejected with 401
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "auth-401"})
    assert r.status_code == 201, r.text
    assert r.json()["attempts"] == 1          # the 401 is handled inside the client, not retried by delivery
    assert grants(mock_sf_url) == ["client_credentials", "client_credentials"]
    assert len(state(mock_sf_url)["leads"]) == 1


def test_refresh_token_auth_mode(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_auth_mode="refresh_token",
                             sf_refresh_token="rt-abc-123")
    with TestClient(create_app(settings)) as c:
        assert c.post("/sync").status_code == 200
        r = c.post("/intake", json=payload(), headers={"Idempotency-Key": "rt-1"})
        assert r.status_code == 201, r.text
    g = state(mock_sf_url)["token_grants"]
    assert [x["grant_type"] for x in g] == ["refresh_token"]
    assert g[0]["refresh_token"] == "rt-abc-123"
    assert g[0]["has_refresh_token"] is True


def test_refresh_token_mode_without_token_fails_cleanly(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_auth_mode="refresh_token", sf_refresh_token="")
    with TestClient(create_app(settings)) as c:
        r = c.post("/sync")
        assert r.status_code == 502
        assert "SF_REFRESH_TOKEN" in r.json()["error"]


def test_refresh_token_used_as_fallback_when_client_credentials_fails(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_refresh_token="rt-fallback")
    httpx.post(mock_sf_url + "/_token_fail_plan", json=["client_credentials"])
    with TestClient(create_app(settings)) as c:
        r = c.post("/sync")
        assert r.status_code == 200, r.text
        r2 = c.post("/intake", json=payload(), headers={"Idempotency-Key": "fb-1"})
        assert r2.status_code == 201, r2.text
    assert grants(mock_sf_url) == ["client_credentials", "refresh_token"]
    g = state(mock_sf_url)["token_grants"][1]
    assert g["refresh_token"] == "rt-fallback"


def test_401_after_fallback_reuses_the_working_grant(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_refresh_token="rt-f")
    httpx.post(mock_sf_url + "/_token_fail_plan", json=["client_credentials"])
    with TestClient(create_app(settings)) as c:
        assert c.post("/sync").status_code == 200          # cc fails -> refresh_token works
        httpx.post(mock_sf_url + "/_expire_tokens")
        r = c.post("/intake", json=payload(), headers={"Idempotency-Key": "fb-2"})
        assert r.status_code == 201, r.text
    # the client remembers refresh_token worked, so the 401 refresh goes straight to it
    assert grants(mock_sf_url) == ["client_credentials", "refresh_token", "refresh_token"]


def test_unsupported_auth_mode_is_rejected(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_auth_mode="password")
    with TestClient(create_app(settings)) as c:
        r = c.post("/sync")
        assert r.status_code == 502
        assert "unsupported SF_AUTH_MODE" in r.json()["error"]
