"""Lead delivery to Salesforce with retry (429 / 5xx), dead-lettering and alerting."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict

import httpx

from . import db
from .config import Settings
from .salesforce_client import SalesforceError

SF_TO_API = {
    "first_name": "FirstName", "last_name": "LastName", "company": "Company", "email": "Email",
    "phone": "Phone", "country": "Country", "state": "State", "industry": "Industry",
    "lead_source": "LeadSource",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_salesforce_fields(normalized: Dict[str, Any], lead_source: str = "Web") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, sf_name in SF_TO_API.items():
        if k == "lead_source":
            out[sf_name] = lead_source
            continue
        v = normalized.get(k)
        if v not in (None, ""):
            out[sf_name] = v
    return out


def forward_lead(settings: Settings, client, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Send the lead to Salesforce. Retries 429/5xx with exponential backoff, then dead-letters
    and fires the dead-letter webhook. Never raises."""
    attempts = 0
    last_error = ""
    for attempt in range(1, max(1, settings.max_attempts) + 1):
        attempts = attempt
        try:
            if settings.sf_transport == "webtolead":
                res = client.post_webtolead(fields)
            else:
                res = client.create_lead(fields)
            return {"status": "forwarded", "salesforce_id": res.get("id"), "attempts": attempts}
        except SalesforceError as exc:
            last_error = str(exc)
            if not exc.retryable or attempt >= settings.max_attempts:
                break
            time.sleep(max(0.0, settings.retry_backoff_base) * (2 ** (attempt - 1)))
        except httpx.HTTPError as exc:  # defensive: treat network errors as retryable
            last_error = f"network error: {exc}"
            if attempt >= settings.max_attempts:
                break
            time.sleep(max(0.0, settings.retry_backoff_base) * (2 ** (attempt - 1)))

    now = utcnow()
    dl_id = db.insert_dead_letter(settings.db_path, now, last_error, attempts, fields)
    alert_status = "not_configured"
    if settings.dead_letter_webhook_url:
        try:
            r = httpx.post(settings.dead_letter_webhook_url, json={
                "type": "lead_dead_letter", "generated_at": now, "dead_letter_id": dl_id,
                "attempts": attempts, "error": last_error, "payload": fields,
            }, timeout=10.0)
            alert_status = f"sent:{r.status_code}"
        except Exception as exc:
            alert_status = f"failed:{type(exc).__name__}"
    return {"status": "dead_letter", "dead_letter_id": dl_id, "attempts": attempts,
            "error": last_error, "alert": alert_status}
