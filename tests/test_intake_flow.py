"""End-to-end intake: forward clean leads, hold junk / Other, hold queue, weekly report."""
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


def test_clean_lead_forwards_to_salesforce(client, mock_sf_url):
    assert client.post("/sync").status_code == 200
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "flow-1"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "forwarded" and body["attempts"] == 1 and body["duplicate"] is False

    leads = state(mock_sf_url)["leads"]
    assert len(leads) == 1
    lead = leads[0]
    assert lead["FirstName"] == "Dana" and lead["LastName"] == "Reyes"
    assert lead["Company"] == "Northwind Labs"
    assert lead["Country"] == "US" and lead["State"] == "NY" and lead["Industry"] == "Software"
    assert lead["LeadSource"] == "Web"
    # the client caches the OAuth token: one token call for sync + intake
    assert state(mock_sf_url)["token_calls"] == 1


def test_junk_lead_is_held_not_forwarded(client, mock_sf_url, settings):
    client.post("/sync")
    r = client.post("/intake", json=payload(company="n/a"), headers={"Idempotency-Key": "flow-junk"})
    assert r.status_code == 202
    j = r.json()
    assert j["status"] == "held" and j["reason"] == "junk_lead"
    assert any(e["field"] == "company" for e in j["errors"])
    assert state(mock_sf_url)["leads"] == []

    hq = client.get("/hold-queue").json()
    assert hq["count"] == 1
    assert hq["items"][0]["reason"] == "junk_lead"
    assert hq["items"][0]["payload"]["company"] == "n/a"


def test_other_industry_routes_to_hold_queue(client, mock_sf_url):
    client.post("/sync")
    r = client.post("/intake", json=payload(industry="Other"), headers={"Idempotency-Key": "flow-other"})
    assert r.status_code == 202
    assert r.json()["reason"] == "other_industry"
    assert state(mock_sf_url)["leads"] == []
    hq = client.get("/hold-queue", params={"reason": "other_industry"}).json()
    assert hq["count"] == 1


def test_weekly_report_counts_holds_by_reason(client):
    client.post("/sync")
    client.post("/intake", json=payload(company="test"), headers={"Idempotency-Key": "w-1"})
    client.post("/intake", json=payload(industry="Other"), headers={"Idempotency-Key": "w-2"})
    rep = client.get("/reports/weekly").json()
    assert rep["holds_in_window"] == 2
    assert rep["holds_by_reason"] == {"junk_lead": 1, "other_industry": 1}
    assert rep["holds_pending_review"] == 2

    export = client.post("/reports/weekly/export").json()
    assert export["written"].endswith(".json")


def test_form_page_served(client):
    r = client.get("/form")
    assert r.status_code == 200
    assert "lead-form" in r.text and "/intake" in r.text


def test_intake_503_before_schema_sync(client):
    r = client.post("/intake", json=payload(), headers={"Idempotency-Key": "no-schema"})
    assert r.status_code == 503 and r.json()["error"] == "schema_not_synced"


def test_schema_change_affects_intake(client, mock_sf_url):
    """Deactivating a country in Salesforce must make intake reject it (schema is authoritative)."""
    import mock_salesforce as ms
    client.post("/sync")
    desc = ms.lead_describe()
    desc["fields"][5]["picklistValues"][2]["active"] = False  # GB off
    httpx.post(mock_sf_url + "/_describe", json=desc)
    assert client.post("/sync").json()["changed"] is True

    r = client.post("/intake", json=payload(country="GB", state=""), headers={"Idempotency-Key": "gb-1"})
    assert r.status_code == 202 and r.json()["reason"] == "junk_lead"
