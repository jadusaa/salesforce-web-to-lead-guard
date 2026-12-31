"""Lead validation: picklist membership, dependent Country->State, dialable phone,
email syntax + placeholder/junk filter. Pure functions, no I/O."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

PHONE_MIN_DIGITS = 7
PHONE_MAX_DIGITS = 15

# Values a banned placeholder would actually contain. Matched case-insensitively on the
# whole trimmed field, plus single-character values via length check.
PLACEHOLDER_VALUES = {
    "", "n/a", "na", "n.a.", "none", "null", "nil", "test", "tests", "testing", "test1",
    "test2", "asdf", "asdfasdf", "qwerty", "xxx", "xx", "xyz", "abc", "-", "--", ".", "..",
    "unknown", "no name", "first", "last", "company", "email", "phone", "your name",
    "your company", "your email",
}
PLACEHOLDER_EMAIL_LOCALS = {
    "n/a", "na", "none", "null", "test", "tests", "testing", "test1", "test2", "asdf",
    "qwerty", "xxx", "x", "a", "abc", "email", "name", "user", "demo", "sample", "foo",
    "bar", "noreply", "no-reply", "info", "admin",
}
PLACEHOLDER_EMAIL_DOMAINS = {
    "example.com", "example.org", "example.net", "test.com", "test.org", "test.net",
    "domain.com", "email.com", "yourdomain.com", "email.example.com",
}

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def normalize_phone_digits(phone: Optional[str]) -> str:
    return re.sub(r"\D", "", phone or "")


def is_dialable_phone(phone: Optional[str]) -> Tuple[bool, str]:
    digits = normalize_phone_digits(phone)
    if not digits:
        return False, "phone_missing"
    if len(digits) < PHONE_MIN_DIGITS:
        return False, f"phone_too_few_digits ({len(digits)}<{PHONE_MIN_DIGITS})"
    if len(digits) > PHONE_MAX_DIGITS:
        return False, f"phone_too_many_digits ({len(digits)}>{PHONE_MAX_DIGITS})"
    if len(set(digits)) == 1:
        return False, "phone_repeated_digit"
    return True, "ok"


def is_placeholder_text(value: Optional[str]) -> bool:
    s = (value or "").strip().lower()
    if len(s) < 2:
        return True
    return s in PLACEHOLDER_VALUES


def is_valid_email(email: Optional[str]) -> Tuple[bool, str]:
    e = (email or "").strip()
    if not e or " " in e:
        return False, "email_missing_or_has_space"
    if not EMAIL_RE.match(e):
        return False, "email_syntax"
    local, _, domain = e.rpartition("@")
    local_l, domain_l = local.lower(), domain.lower()
    if len(local_l) < 2 or local_l in PLACEHOLDER_EMAIL_LOCALS:
        return False, "email_placeholder_local"
    if domain_l in PLACEHOLDER_EMAIL_DOMAINS:
        return False, "email_placeholder_domain"
    if local_l.startswith("test") and local_l[4:].isdigit():
        return False, "email_placeholder_local"
    return True, "ok"


def validate_lead(payload: Dict[str, Any], schema: Dict[str, Any]) -> Dict[str, Any]:
    """Validate against the synced picklist schema.

    Returns {"valid": bool, "errors": [{field, code, message}], "industry_other": bool,
             "normalized": {...}}
    """
    errors: List[Dict[str, str]] = []

    def err(field: str, code: str, message: str) -> None:
        errors.append({"field": field, "code": code, "message": message})

    first_name = (payload.get("first_name") or "").strip()
    last_name = (payload.get("last_name") or "").strip()
    company = (payload.get("company") or "").strip()
    email = (payload.get("email") or "").strip()
    phone = (payload.get("phone") or "").strip()
    country = (payload.get("country") or "").strip()
    state = (payload.get("state") or "").strip()
    industry = (payload.get("industry") or "").strip()

    for field, value in (("first_name", first_name), ("last_name", last_name), ("company", company)):
        if not value:
            err(field, "required", f"{field} is required")
        elif is_placeholder_text(value):
            err(field, "placeholder", f"{field} looks like a placeholder ({value!r})")

    ok, why = is_valid_email(email)
    if not ok:
        err("email", why if why != "email_syntax" else "email_syntax", "email is not valid")

    ok, why = is_dialable_phone(phone)
    if not ok:
        err("phone", why.split(" ")[0], f"phone is not dialable ({why})")

    country_values = {c["value"] for c in schema.get("countries", [])}
    state_by_value = {s["value"]: s for s in schema.get("states", [])}
    industry_values = {i["value"] for i in schema.get("industries", [])}

    if not country:
        err("country", "required", "country is required")
    elif country not in country_values:
        err("country", "not_in_picklist", f"country {country!r} is not an active picklist value")

    states_for_country = [s for s in schema.get("states", []) if country in (s.get("valid_for") or [])]
    if country in country_values:
        if not state and states_for_country:
            err("state", "required", "state is required for this country")
        elif state:
            s = state_by_value.get(state)
            if not s:
                err("state", "not_in_picklist", f"state {state!r} is not an active picklist value")
            elif country not in (s.get("valid_for") or []):
                err("state", "not_valid_for_country",
                    f"state {state!r} is not a valid state for country {country!r}")

    industry_other = industry == "Other"
    if not industry:
        err("industry", "required", "industry is required")
    elif not industry_other and industry not in industry_values:
        err("industry", "not_in_picklist", f"industry {industry!r} is not an active picklist value")

    return {
        "valid": not errors,
        "errors": errors,
        "industry_other": industry_other,
        "normalized": {
            "first_name": first_name,
            "last_name": last_name,
            "company": company,
            "email": email,
            "phone": phone,
            "phone_digits": normalize_phone_digits(phone),
            "country": country,
            "state": state,
            "industry": industry,
        },
    }
