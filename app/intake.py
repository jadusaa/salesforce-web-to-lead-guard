"""Intake pipeline: idempotency -> validate -> hold or forward."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from . import db
from .delivery import forward_lead, to_salesforce_fields
from .picklist_sync import load_latest
from .validators import validate_lead


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def derive_idempotency_key(payload: Dict[str, Any]) -> str:
    base = {k: (str(payload.get(k) or "").strip().lower()) for k in
            ("email", "phone", "country", "state", "industry", "company", "first_name", "last_name")}
    return "auto:" + hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()


def handle_intake(settings, client, payload: Dict[str, Any],
                  header_key: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    now = utcnow()
    if not isinstance(payload, dict):
        return 400, {"status": "error", "error": "body must be a JSON object"}

    key = (header_key or payload.get("idempotency_key") or "").strip() or derive_idempotency_key(payload)
    existing = db.get_idempotency(settings.db_path, key)
    if existing is not None:
        out = dict(existing)
        out["duplicate"] = True
        out["idempotency_key"] = key
        return 200, out

    version, schema = load_latest(settings)
    if schema is None:
        return 503, {"status": "error", "error": "schema_not_synced",
                     "detail": "call POST /sync before accepting leads"}

    result = validate_lead(payload, schema)
    if not result["valid"]:
        hold_id = db.insert_hold(settings.db_path, now, "junk_lead", result["errors"], payload)
        body = {"status": "held", "reason": "junk_lead", "hold_id": hold_id,
                "errors": result["errors"], "schema_version": version, "idempotency_key": key}
        db.save_idempotency(settings.db_path, key, body, now)
        return 202, body

    if result["industry_other"]:
        hold_id = db.insert_hold(settings.db_path, now, "other_industry",
                                 {"industry": "Other", "note": "routes to a human per policy"}, payload)
        body = {"status": "held", "reason": "other_industry", "hold_id": hold_id,
                "schema_version": version, "idempotency_key": key}
        db.save_idempotency(settings.db_path, key, body, now)
        return 202, body

    fields = to_salesforce_fields(result["normalized"], settings.sf_lead_source)
    delivery = forward_lead(settings, client, fields)
    if delivery["status"] == "forwarded":
        body = {"status": "forwarded", "salesforce_id": delivery.get("salesforce_id"),
                "attempts": delivery.get("attempts"), "schema_version": version, "idempotency_key": key,
                "duplicate": False}
        db.save_idempotency(settings.db_path, key, body, now)
        return 201, body

    return 502, {"status": "dead_letter", "dead_letter_id": delivery.get("dead_letter_id"),
                 "attempts": delivery.get("attempts"), "error": delivery.get("error"),
                 "schema_version": version}
