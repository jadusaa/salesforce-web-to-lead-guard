"""Unit tests for validators: picklist membership, dependent state, phone, email junk filter."""
import mock_salesforce as ms
from app.picklist_sync import build_schema
from app.validators import is_dialable_phone, is_placeholder_text, is_valid_email, validate_lead

SCHEMA = build_schema(ms.lead_describe())


def good(**over):
    p = {
        "first_name": "Dana", "last_name": "Reyes", "company": "Northwind Labs",
        "email": "dana.reyes@northwindlabs.com", "phone": "+1 415 555 0199",
        "country": "US", "state": "NY", "industry": "Software",
    }
    p.update(over)
    return p


def codes(result):
    return {e["code"] for e in result["errors"]}


# ---- phone ----
def test_phone_dialable():
    assert is_dialable_phone("+1 (415) 555-0199")[0] is True
    assert is_dialable_phone("1234567")[0] is True
    assert is_dialable_phone("123456")[0] is False          # too few digits
    assert is_dialable_phone("0000000000")[0] is False      # repeated digit
    assert is_dialable_phone("call me maybe")[0] is False
    assert is_dialable_phone("12345678901234567890")[0] is False  # > 15 digits


# ---- email ----
def test_email_validation_and_placeholder_filter():
    assert is_valid_email("dana.reyes@northwindlabs.com")[0] is True
    assert is_valid_email("not-an-email")[0] is False
    assert is_valid_email("a@b.com")[0] is False            # single-char local part
    assert is_valid_email("test@acme.com")[0] is False      # placeholder local
    assert is_valid_email("n/a@acme.com")[0] is False
    assert is_valid_email("john@example.com")[0] is False   # placeholder domain
    assert is_valid_email("test123@acme.com")[0] is False


def test_placeholder_text():
    for bad in ("n/a", "N/A", "test", "x", "", "none", "asdf"):
        assert is_placeholder_text(bad) is True, bad
    for ok in ("Dana", "Acme Ltd", "Northwind"):
        assert is_placeholder_text(ok) is False, ok


# ---- picklist / dependent state ----
def test_valid_lead_passes():
    r = validate_lead(good(), SCHEMA)
    assert r["valid"] is True and r["errors"] == [] and r["industry_other"] is False


def test_country_must_be_active_picklist_value():
    r = validate_lead(good(country="Atlantis"), SCHEMA)
    assert not r["valid"] and "not_in_picklist" in codes(r)


def test_state_must_belong_to_country():
    r = validate_lead(good(country="US", state="ON"), SCHEMA)
    assert not r["valid"] and "not_valid_for_country" in codes(r)
    r2 = validate_lead(good(country="CA", state="ON"), SCHEMA)
    assert r2["valid"] is True


def test_state_required_when_country_has_states():
    r = validate_lead(good(state=""), SCHEMA)
    assert not r["valid"] and "required" in codes(r)


def test_unknown_state_rejected():
    r = validate_lead(good(state="ZZ"), SCHEMA)
    assert not r["valid"] and "not_in_picklist" in codes(r)


def test_industry_other_is_valid_but_routes_to_hold():
    r = validate_lead(good(industry="Other"), SCHEMA)
    assert r["valid"] is True and r["industry_other"] is True


def test_unknown_industry_rejected():
    r = validate_lead(good(industry="Crypto Mines"), SCHEMA)
    assert not r["valid"] and "not_in_picklist" in codes(r)


# ---- junk fields ----
def test_placeholder_company_is_junk():
    r = validate_lead(good(company="n/a"), SCHEMA)
    assert not r["valid"] and "placeholder" in codes(r)


def test_single_char_name_is_junk():
    r = validate_lead(good(first_name="x"), SCHEMA)
    assert not r["valid"] and "placeholder" in codes(r)


def test_fake_email_is_junk():
    r = validate_lead(good(email="test@acme.com"), SCHEMA)
    assert not r["valid"] and "email_placeholder_local" in codes(r)
