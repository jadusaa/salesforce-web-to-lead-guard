"""Local mock Salesforce used only by the test suite (zero real calls, zero cost).

Implements:
  POST /services/oauth2/token   (mints a token per grant; records every grant_type)
  GET  /services/data/{ver}/sobjects/Lead/describe
  POST /services/data/{ver}/sobjects/Lead
  POST /servlet.WebToLead
  POST /_webhook        (drift + dead-letter alert sink)
  POST /_describe       (replace the describe payload to simulate drift)
  POST /_fail_plan      (queue HTTP codes for the next delivery attempts, e.g. [429, 500])
  POST /_expire_tokens  (invalidate all issued bearers -> next API call gets 401)
  POST /_token_fail_plan (queue a grant_type that should fail, e.g. ["client_credentials"])
  POST /_reset          (clean slate between tests)
  GET  /_state          (leads, webtolead, webhooks, token_grants)
"""
from __future__ import annotations

import base64
import time
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

app = FastAPI()


def encode_valid_for(indices: List[int], total: int) -> str:
    raw = bytearray((total + 7) // 8)
    for i in indices:
        if 0 <= i < total:
            raw[i // 8] |= 1 << (7 - (i % 8))
    return base64.b64encode(bytes(raw)).decode("ascii")


def lead_describe(countries: Optional[List[Any]] = None,
                  states: Optional[List[Any]] = None,
                  industries: Optional[List[Any]] = None) -> Dict[str, Any]:
    countries = countries or [("US", "United States"), ("CA", "Canada"), ("GB", "United Kingdom")]
    states = states or [("NY", "New York", [0]), ("CA", "California", [0]), ("ON", "Ontario", [1])]
    industries = industries or [("Software", "Software"), ("Retail", "Retail"), ("Finance", "Finance")]
    n = len(countries)
    cvals = [{"value": v, "label": l, "active": True, "validFor": None} for v, l in countries]
    svals = [{"value": v, "label": l, "active": True, "validFor": encode_valid_for(idx, n)}
             for v, l, idx in states]
    ivals = [{"value": v, "label": l, "active": True} for v, l in industries]
    return {
        "name": "Lead",
        "fields": [
            {"name": "FirstName", "type": "string", "label": "First Name"},
            {"name": "LastName", "type": "string", "label": "Last Name"},
            {"name": "Company", "type": "string", "label": "Company"},
            {"name": "Email", "type": "email", "label": "Email"},
            {"name": "Phone", "type": "phone", "label": "Phone"},
            {"name": "Country", "type": "picklist", "label": "Country", "picklistValues": cvals},
            {"name": "State", "type": "picklist", "label": "State", "controllingField": "Country",
             "picklistValues": svals},
            {"name": "Industry", "type": "picklist", "label": "Industry", "picklistValues": ivals},
        ],
    }


STATE: Dict[str, Any] = {}


def reset() -> None:
    STATE.clear()
    STATE.update(describe=lead_describe(), leads=[], webtolead=[], webhooks=[], fail_plan=[],
                 tokens=[], token_grants=[], token_fail_plan=[], token_counter=0)


reset()


def _auth_ok(request: Request) -> bool:
    auth = request.headers.get("authorization") or ""
    return auth.startswith("Bearer ") and auth[7:] in STATE["tokens"]


@app.get("/health")
def health():
    return {"status": "ok", "mock": True}


@app.post("/services/oauth2/token")
async def token(request: Request):
    """Mints a new bearer token for the requested grant. Every grant is recorded so tests
    can assert which flow ran; /_token_fail_plan can queue a failing grant_type."""
    form = await request.form()
    grant = str(form.get("grant_type") or "")
    if not form.get("client_id") or not form.get("client_secret"):
        return JSONResponse({"error": "invalid_client"}, status_code=400)
    if grant in STATE["token_fail_plan"]:
        STATE["token_fail_plan"].remove(grant)
        STATE["token_grants"].append({
            "grant_type": grant, "client_id": form.get("client_id"),
            "has_refresh_token": bool(form.get("refresh_token")),
            "refresh_token": form.get("refresh_token"), "scope": form.get("scope"),
            "failed": True,
        })
        return JSONResponse({"error": "invalid_grant", "error_description": "simulated failure"}, status_code=400)
    if grant == "refresh_token" and not form.get("refresh_token"):
        return JSONResponse({"error": "invalid_request", "error_description": "missing refresh_token"}, status_code=400)
    STATE["token_counter"] += 1
    tok = "mock-access-token-" + str(STATE["token_counter"])
    STATE["tokens"].append(tok)
    STATE["token_grants"].append({
        "grant_type": grant, "client_id": form.get("client_id"),
        "has_refresh_token": bool(form.get("refresh_token")),
        "refresh_token": form.get("refresh_token"), "scope": form.get("scope"),
    })
    base = str(request.base_url).rstrip("/")
    body = {"access_token": tok, "instance_url": base, "token_type": "Bearer",
            "issued_at": str(int(time.time()))}
    if grant == "refresh_token":
        body["refresh_token"] = form.get("refresh_token")
    return body


@app.get("/services/data/{ver}/sobjects/Lead/describe")
def describe(ver: str, request: Request):
    if not _auth_ok(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(STATE["describe"])


def _fail_next() -> Optional[int]:
    if STATE["fail_plan"]:
        return int(STATE["fail_plan"].pop(0))
    return None


@app.post("/services/data/{ver}/sobjects/Lead")
async def create_lead(ver: str, request: Request):
    if not _auth_ok(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    code = _fail_next()
    if code is not None and code >= 400:
        return JSONResponse({"error": "simulated failure", "code": code}, status_code=code)
    payload = await request.json()
    STATE["leads"].append(payload)
    return JSONResponse({"id": "00Qmock%04d" % len(STATE["leads"]), "success": True}, status_code=201)


@app.post("/servlet.WebToLead")
async def webtolead(request: Request):
    code = _fail_next()
    if code is not None and code >= 400:
        return PlainTextResponse("simulated failure", status_code=code)
    form = dict(await request.form())
    STATE["webtolead"].append(form)
    return PlainTextResponse("<html><body>Thank you</body></html>", status_code=200)


@app.post("/_webhook")
async def webhook(request: Request):
    STATE["webhooks"].append(await request.json())
    return {"ok": True}


@app.post("/_reset")
def _reset():
    reset()
    return {"ok": True}


@app.post("/_describe")
async def _describe(request: Request):
    STATE["describe"] = await request.json()
    return {"ok": True}


@app.post("/_fail_plan")
async def _fail_plan(request: Request):
    STATE["fail_plan"] = await request.json()
    return {"ok": True}


@app.post("/_expire_tokens")
def _expire_tokens():
    """Simulate access-token expiry / revocation: every issued bearer is now rejected."""
    STATE["tokens"].clear()
    return {"ok": True}


@app.post("/_token_fail_plan")
async def _token_fail_plan(request: Request):
    """Queue grant_types that should fail once (e.g. ["client_credentials"])."""
    STATE["token_fail_plan"] = await request.json()
    return {"ok": True}


@app.get("/_state")
def _state():
    return {"leads": STATE["leads"], "webtolead": STATE["webtolead"], "webhooks": STATE["webhooks"],
            "token_calls": len(STATE["token_grants"]), "token_grants": STATE["token_grants"]}
