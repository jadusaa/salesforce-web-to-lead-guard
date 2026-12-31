"""Duplicate-submit protection."""
import httpx


def payload(**over):
    p = {
        "first_name": "Dana", "last_name": "Reyes", "company": "Northwind Labs",
        "email": "dana.reyes@northwindlabs.com", "phone": "+1 415 555 0199",
        "country": "US", "state": "NY", "industry": "Software",
    }
    p.update(over)
    return p


def leads(mock_sf_url):
    return httpx.get(mock_sf_url + "/_state").json()["leads"]


def test_same_idempotency_key_blocks_second_submit(client, mock_sf_url):
    client.post("/sync")
    r1 = client.post("/intake", json=payload(), headers={"Idempotency-Key": "k-123"})
    assert r1.status_code == 201
    r2 = client.post("/intake", json=payload(), headers={"Idempotency-Key": "k-123"})
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True and r2.json()["status"] == "forwarded"
    assert len(leads(mock_sf_url)) == 1


def test_same_payload_without_key_is_deduped(client, mock_sf_url):
    client.post("/sync")
    r1 = client.post("/intake", json=payload())
    r2 = client.post("/intake", json=payload())
    assert r1.status_code == 201 and r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert len(leads(mock_sf_url)) == 1


def test_same_key_different_payload_is_still_a_duplicate(client, mock_sf_url):
    client.post("/sync")
    r1 = client.post("/intake", json=payload(), headers={"Idempotency-Key": "k-xyz"})
    r2 = client.post("/intake", json=payload(email="other.person@northwindlabs.com"),
                     headers={"Idempotency-Key": "k-xyz"})
    assert r1.status_code == 201 and r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert len(leads(mock_sf_url)) == 1


def test_body_idempotency_key_is_honoured(client, mock_sf_url):
    client.post("/sync")
    r1 = client.post("/intake", json=payload(idempotency_key="body-key-1"))
    r2 = client.post("/intake", json=payload(idempotency_key="body-key-1"))
    assert r1.status_code == 201 and r2.status_code == 200 and r2.json()["duplicate"] is True
    assert len(leads(mock_sf_url)) == 1


def test_held_submission_is_also_idempotent(client, mock_sf_url):
    client.post("/sync")
    r1 = client.post("/intake", json=payload(industry="Other"), headers={"Idempotency-Key": "k-hold"})
    r2 = client.post("/intake", json=payload(industry="Other"), headers={"Idempotency-Key": "k-hold"})
    assert r1.status_code == 202 and r2.status_code == 200 and r2.json()["duplicate"] is True
    assert client.get("/hold-queue").json()["count"] == 1
