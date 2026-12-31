"""Picklist sync, versioning, drift detection and the drift webhook."""
import json

import httpx
import mock_salesforce as ms
from app import db
from app.picklist_sync import (build_schema, decode_valid_for, encode_valid_for, run_sync)
from app.salesforce_client import SalesforceClient


def test_valid_for_bitmap_roundtrip():
    vf = encode_valid_for([0, 2], 4)
    assert decode_valid_for(vf, 4) == [0, 2]
    assert decode_valid_for(None, 3) == [0, 1, 2]


def test_initial_sync_writes_versioned_schema(settings):
    out = run_sync(SalesforceClient(settings), settings)
    assert out["changed"] is True and out["initial"] is True and out["version"] == 1
    assert settings.latest_path.exists()
    assert (settings.versions_dir / "picklist_schema_v0001.json").exists()

    schema = json.loads(settings.latest_path.read_text())
    assert [c["value"] for c in schema["countries"]] == ["US", "CA", "GB"]
    ny = next(s for s in schema["states"] if s["value"] == "NY")
    on = next(s for s in schema["states"] if s["value"] == "ON")
    assert ny["valid_for"] == ["US"]
    assert on["valid_for"] == ["CA"]
    assert [i["value"] for i in schema["industries"]] == ["Software", "Retail", "Finance"]


def test_second_sync_without_changes_is_a_noop(settings, mock_sf_url):
    client = SalesforceClient(settings)
    run_sync(client, settings)
    out = run_sync(client, settings)
    assert out["changed"] is False
    assert out["version"] == 1
    assert not (settings.versions_dir / "picklist_schema_v0002.json").exists()
    state = httpx.get(mock_sf_url + "/_state").json()
    assert state["webhooks"] == []
    con = db.connect(settings.db_path)
    assert con.execute("select count(*) from drift_events").fetchone()[0] == 0


def test_drift_detects_added_renamed_deactivated_and_fires_webhook(settings, mock_sf_url):
    client = SalesforceClient(settings)
    run_sync(client, settings)

    new_desc = ms.lead_describe(
        countries=[("US", "United States"), ("CA", "Canada"), ("MX", "Mexico")],
        states=[("NY", "New York", [0]), ("CA", "California", [0]), ("ON", "Ontario", [1])],
        industries=[("Software", "Software & SaaS"), ("Retail", "Retail"), ("Finance", "Finance")],
    )
    # deactivate Canada in place (same value code, active -> False)
    new_desc["fields"][5]["picklistValues"][1]["active"] = False
    httpx.post(mock_sf_url + "/_describe", json=new_desc)

    out = run_sync(client, settings)
    assert out["changed"] is True and out["version"] == 2
    kinds = {(c["type"], c["field"], c["value"]) for c in out["changes"]}
    assert ("added", "Country", "MX") in kinds
    assert ("deactivated", "Country", "CA") in kinds
    assert ("renamed", "Industry", "Software") in kinds
    assert out["webhook"] == "sent:200"

    state = httpx.get(mock_sf_url + "/_state").json()
    hooks = [w for w in state["webhooks"] if w.get("type") == "picklist_drift"]
    assert len(hooks) == 1
    assert hooks[0]["version"] == 2
    assert any(c["type"] == "added" for c in hooks[0]["changes"])

    con = db.connect(settings.db_path)
    row = con.execute("select version, summary, webhook_status from drift_events").fetchone()
    assert row["version"] == 2 and row["webhook_status"] == "sent:200"
    v2 = json.loads((settings.versions_dir / "picklist_schema_v0002.json").read_text())
    assert "MX" in [c["value"] for c in v2["countries"]]
    assert "CA" not in [c["value"] for c in v2["countries"]]  # inactive is not offered to the form
    assert (settings.latest_path.read_text() == (settings.versions_dir / "picklist_schema_v0002.json").read_text())


def test_dependency_change_detected(settings, mock_sf_url):
    client = SalesforceClient(settings)
    run_sync(client, settings)
    new_desc = ms.lead_describe(states=[("NY", "New York", [0, 1]), ("CA", "California", [0]),
                                        ("ON", "Ontario", [1])])
    httpx.post(mock_sf_url + "/_describe", json=new_desc)
    out = run_sync(client, settings)
    dep = [c for c in out["changes"] if c["type"] == "dependency_changed" and c["value"] == "NY"]
    assert dep and "CA" in dep[0]["added_countries"]


def test_sync_endpoint_and_schema_endpoint(client):
    r = client.post("/sync")
    assert r.status_code == 200 and r.json()["version"] == 1
    s = client.get("/schema")
    assert s.status_code == 200
    assert any(c["value"] == "US" for c in s.json()["countries"])


def test_schema_endpoint_404_before_sync(client):
    assert client.get("/schema").status_code == 404
