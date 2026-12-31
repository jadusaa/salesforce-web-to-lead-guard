"""Web-to-Lead servlet transport (alternate to the REST Lead API)."""
import httpx
from fastapi.testclient import TestClient

from conftest import make_settings
from app.main import create_app


def payload(**over):
    p = {
        "first_name": "Dana", "last_name": "Reyes", "company": "Northwind Labs",
        "email": "dana.reyes@northwindlabs.com", "phone": "+1 415 555 0199",
        "country": "US", "state": "NY", "industry": "Software",
    }
    p.update(over)
    return p


def test_webtolead_transport_posts_form(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_transport="webtolead", sf_org_id="00Dmock000000001")
    app = create_app(settings)
    with TestClient(app) as c:
        assert c.post("/sync").status_code == 200
        r = c.post("/intake", json=payload(), headers={"Idempotency-Key": "wtl-1"})
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "forwarded"

    state = httpx.get(mock_sf_url + "/_state").json()
    assert state["leads"] == []          # nothing went over the REST Lead API
    assert len(state["webtolead"]) == 1
    form = state["webtolead"][0]
    assert form["first_name"] == "Dana" and form["last_name"] == "Reyes"
    assert form["email"] == "dana.reyes@northwindlabs.com"
    assert form["country"] == "US" and form["state"] == "NY" and form["industry"] == "Software"
    assert form["oid"] == "00Dmock000000001"
    assert form["lead_source"] == "Web"


def test_webtolead_retry_on_500(mock_sf_url, tmp_path):
    settings = make_settings(mock_sf_url, tmp_path, sf_transport="webtolead")
    app = create_app(settings)
    with TestClient(app) as c:
        c.post("/sync")
        httpx.post(mock_sf_url + "/_fail_plan", json=[500])
        r = c.post("/intake", json=payload(), headers={"Idempotency-Key": "wtl-2"})
        assert r.status_code == 201 and r.json()["attempts"] == 2
    assert len(httpx.get(mock_sf_url + "/_state").json()["webtolead"]) == 1
