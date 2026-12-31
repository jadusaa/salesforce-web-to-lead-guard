"""Picklist sync + drift detector.

Pulls the Lead describe from Salesforce, turns Country / State / Industry into a
versioned schema JSON, and raises a drift alert when an option is added, renamed,
deactivated, removed, or when a State's Country dependency changes.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from . import db

TRACKED_FIELDS = ("Country", "State", "Industry")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode_valid_for(indices: List[int], total: int) -> str:
    """Salesforce dependent-picklist bitmap: MSB-first bits over the controlling values."""
    raw = bytearray((total + 7) // 8)
    for i in indices:
        if 0 <= i < total:
            raw[i // 8] |= 1 << (7 - (i % 8))
    return base64.b64encode(bytes(raw)).decode("ascii")


def decode_valid_for(valid_for: Optional[str], controlling_count: int) -> List[int]:
    if valid_for is None:
        return list(range(controlling_count))
    try:
        raw = base64.b64decode(valid_for)
    except Exception:
        return list(range(controlling_count))
    out = []
    for i in range(controlling_count):
        byte = raw[i // 8] if (i // 8) < len(raw) else 0
        if (byte >> (7 - (i % 8))) & 1:
            out.append(i)
    return out


def _field(describe: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    for f in describe.get("fields", []) or []:
        if f.get("name") == name:
            return f
    return None


def _values(field: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not field:
        return []
    return list(field.get("picklistValues") or [])


def build_schema(describe: Dict[str, Any], api_version: str = "v61.0", generated_at: Optional[str] = None) -> Dict[str, Any]:
    now = generated_at or utcnow()
    all_values: Dict[str, List[Dict[str, Any]]] = {}

    country_field = _field(describe, "Country")
    countries_raw = _values(country_field)
    country_codes_full = [v.get("value") for v in countries_raw]
    country_index = {v: i for i, v in enumerate(country_codes_full)}

    all_values["Country"] = [
        {"value": v.get("value"), "label": v.get("label"), "active": bool(v.get("active", True))}
        for v in countries_raw
    ]

    industry_field = _field(describe, "Industry")
    all_values["Industry"] = [
        {"value": v.get("value"), "label": v.get("label"), "active": bool(v.get("active", True))}
        for v in _values(industry_field)
    ]

    state_field = _field(describe, "State")
    controlling_name = (state_field or {}).get("controllingField") or "Country"
    if controlling_name == "Country":
        controlling_codes = country_codes_full
    else:
        controlling_codes = [v.get("value") for v in _values(_field(describe, controlling_name))]
    states_raw = _values(state_field)
    states_all: List[Dict[str, Any]] = []
    for v in states_raw:
        idxs = decode_valid_for(v.get("validFor"), len(controlling_codes))
        valid_for = [controlling_codes[i] for i in idxs if i < len(controlling_codes)]
        # keep only active countries in the active-state dependency map
        active_country_set = {c["value"] for c in all_values["Country"] if c["active"]}
        states_all.append({
            "value": v.get("value"), "label": v.get("label"), "active": bool(v.get("active", True)),
            "valid_for": sorted([c for c in valid_for if c in active_country_set]),
        })
    all_values["State"] = states_all

    return {
        "api_version": api_version,
        "generated_at": now,
        "source": "salesforce Lead describe",
        "countries": [{"value": v["value"], "label": v["label"]} for v in all_values["Country"] if v["active"]],
        "states": [{"value": s["value"], "label": s["label"], "valid_for": s["valid_for"]}
                   for s in all_values["State"] if s["active"]],
        "industries": [{"value": v["value"], "label": v["label"]} for v in all_values["Industry"] if v["active"]],
        "all_values": all_values,
    }


def diff_schemas(old: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, Any]]:
    changes: List[Dict[str, Any]] = []
    old_all = old.get("all_values", {})
    new_all = new.get("all_values", {})
    for field in TRACKED_FIELDS:
        o = {v["value"]: v for v in old_all.get(field, [])}
        n = {v["value"]: v for v in new_all.get(field, [])}
        for val, v in n.items():
            if val not in o:
                if v.get("active"):
                    changes.append({"type": "added", "field": field, "value": val, "label": v.get("label")})
            else:
                ov = o[val]
                if ov.get("label") != v.get("label"):
                    changes.append({"type": "renamed", "field": field, "value": val,
                                    "old_label": ov.get("label"), "new_label": v.get("label")})
                if ov.get("active") and not v.get("active"):
                    changes.append({"type": "deactivated", "field": field, "value": val, "label": v.get("label")})
                elif (not ov.get("active")) and v.get("active"):
                    changes.append({"type": "reactivated", "field": field, "value": val, "label": v.get("label")})
        for val, v in o.items():
            if val not in n:
                changes.append({"type": "removed", "field": field, "value": val, "label": v.get("label")})
        if field == "State":
            for val, nv in n.items():
                if val in o and nv.get("active"):
                    old_dep = set(o[val].get("valid_for") or [])
                    new_dep = set(nv.get("valid_for") or [])
                    if old_dep != new_dep:
                        changes.append({
                            "type": "dependency_changed", "field": "State", "value": val,
                            "added_countries": sorted(new_dep - old_dep),
                            "removed_countries": sorted(old_dep - new_dep),
                        })
    return changes


def summarize_changes(changes: List[Dict[str, Any]]) -> str:
    if not changes:
        return "no drift"
    parts = []
    for c in changes:
        if c["type"] == "renamed":
            parts.append(f"{c['field']} renamed {c['value']}: {c.get('old_label')} -> {c.get('new_label')}")
        elif c["type"] == "dependency_changed":
            parts.append(f"State {c['value']} dependency changed (+{','.join(c.get('added_countries') or []) or '-'} / -{','.join(c.get('removed_countries') or []) or '-'})")
        elif c["type"] == "added":
            parts.append(f"{c['field']} added {c['value']}")
        elif c["type"] == "removed":
            parts.append(f"{c['field']} removed {c['value']}")
        else:
            parts.append(f"{c['field']} {c['type']} {c['value']}")
    return f"{len(changes)} drift change(s): " + "; ".join(parts)


def load_latest(settings) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    p = settings.latest_path
    if not p.exists():
        return None, None
    data = json.loads(p.read_text())
    return data.get("version"), data


def write_version(settings, version: int, schema: Dict[str, Any]) -> Path:
    settings.versions_dir.mkdir(parents=True, exist_ok=True)
    p = settings.versions_dir / f"picklist_schema_v{version:04d}.json"
    text = json.dumps(schema, indent=2, sort_keys=True)
    p.write_text(text)
    settings.latest_path.write_text(text)
    return p


def fire_webhook(url: str, payload: Dict[str, Any], timeout: float = 10.0) -> str:
    try:
        r = httpx.post(url, json=payload, timeout=timeout)
        return f"sent:{r.status_code}"
    except Exception as exc:  # never let an alert failure break a sync
        return f"failed:{type(exc).__name__}"


def run_sync(client, settings, now: Optional[str] = None) -> Dict[str, Any]:
    now = now or utcnow()
    db.init_db(settings.db_path)  # CLI/one-off callers must not need a separate setup step
    describe = client.describe_lead()
    schema = build_schema(describe, api_version=settings.sf_api_version, generated_at=now)
    old_version, old = load_latest(settings)

    if old is None:
        schema["version"] = 1
        path = write_version(settings, 1, schema)
        db.insert_schema_version(settings.db_path, 1, now, str(path), 0)
        return {"changed": True, "initial": True, "version": 1, "previous_version": None,
                "summary": "initial picklist schema", "changes": [], "path": str(path),
                "webhook": None}

    changes = diff_schemas(old, schema)
    if not changes:
        return {"changed": False, "initial": False, "version": old_version, "previous_version": old_version,
                "summary": "no drift", "changes": [], "path": str(settings.latest_path), "webhook": None}

    version = int(old_version) + 1
    schema["version"] = version
    path = write_version(settings, version, schema)
    db.insert_schema_version(settings.db_path, version, now, str(path), len(changes))
    summary = summarize_changes(changes)

    webhook_status = "not_configured"
    if settings.drift_webhook_url:
        webhook_status = fire_webhook(settings.drift_webhook_url, {
            "type": "picklist_drift", "generated_at": now, "version": version,
            "previous_version": old_version, "summary": summary, "changes": changes,
        })
    db.insert_drift_event(settings.db_path, now, version, summary, changes, webhook_status)
    return {"changed": True, "initial": False, "version": version, "previous_version": old_version,
            "summary": summary, "changes": changes, "path": str(path), "webhook": webhook_status}
