"""Delivery retries on 429/5xx, dead-lettering and alerts."""
import httpx

from app import db


def payload(**over):
    p = {
        "first_name": "Dana", "last_name": "Reyes", "company": "Northwind Labs",
        "email": "dana.reyes@northwindlabs.com", "phone": "+1 415 555 0199",
        "country": "US", "state": "NY", "industry": "Software",
    }
    p.update(over)
    return p


def state(mock_sf_url):
    return httpx.get(mock_sf_url + "/_state").json()


def set_fail_plan(mock_sf_url, codes):
    httpx.post(mock_sf_url + "/_fail_plan", json=codes)


def test_retries_429_then_500_then_succeeds(client, mock_sf_url):
    client.post("/sync")
    set_fail_plan(mock_sf_url, [429, 500])
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "retry-ok"})
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["status"] == "forwarded" and j["attempts"] == 3
    assert len(state(mock_sf_url)["leads"]) == 1


def test_dead_letter_after_exhaustion_with_alert(client, mock_sf_url, settings):
    client.post("/sync")
    set_fail_plan(mock_sf_url, [500, 500, 500])
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "dl-1"})
    assert r.status_code == 502
    j = r.json()
    assert j["status"] == "dead_letter" and j["attempts"] == 3
    assert state(mock_sf_url)["leads"] == []

    con = db.connect(settings.db_path)
    dl = con.execute("select error, attempts from dead_letters").fetchone()
    assert dl["attempts"] == 3 and "500" in dl["error"]

    hooks = [w for w in state(mock_sf_url)["webhooks"] if w.get("type") == "lead_dead_letter"]
    assert len(hooks) == 1 and hooks[0]["attempts"] == 3

    # a dead-lettered submission is not recorded as idempotent, so a later retry can succeed
    r2 = client.post("/intake", json=payload(), headers={"Idempotency-Key": "dl-1"})
    assert r2.status_code == 201
    assert len(state(mock_sf_url)["leads"]) == 1


def test_400_is_not_retried(client, mock_sf_url):
    client.post("/sync")
    set_fail_plan(mock_sf_url, [400])
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "bad-400"})
    assert r.status_code == 502
    assert r.json()["attempts"] == 1
