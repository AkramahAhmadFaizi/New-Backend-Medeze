"""30-minute login session after a phone OTP: created by verify, checked on every call,
ends on expiry or logout, and never stored in a usable form."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.services.clients as clients_svc
import app.services.otp as otp_svc
import app.tokens as tokens
from app.integrations.otp_provider import FakeOtpProvider
from app.main import app
from tests.fakes import FakeSupabase

PHONE = "+919000000041"
NEW_CLIENT = {"phone": PHONE, "source": "web", "first_name": "Asha",
              "email": "asha@example.com", "dob": "1995-06-15"}


@pytest.fixture
def env(monkeypatch):
    db, provider = FakeSupabase(), FakeOtpProvider()
    for mod in (otp_svc, clients_svc, tokens):
        monkeypatch.setattr(mod, "get_supabase", lambda: db)
    monkeypatch.setattr(otp_svc, "get_otp_provider", lambda: provider)
    return TestClient(app), db, provider


def login(c, provider, phone=PHONE):
    assert c.post("/auth/otp/send", json={"phone": phone}).status_code == 202
    r = c.post("/auth/otp/verify", json={"phone": phone, "code": provider.last_code(phone)},
               headers={"User-Agent": "pytest-browser"})
    assert r.status_code == 200, r.text
    return r.json(), {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_verify_starts_a_30_minute_session(env):
    c, db, p = env
    body, _ = login(c, p)
    assert body["expires_in"] == 1800 and body["access_token"].startswith("mdz_")
    (row,) = db.db["auth_sessions"]
    assert row["phone"] == PHONE and row["user_agent"] == "pytest-browser"
    created, expires = (datetime.fromisoformat(row[k]) for k in ("created_at", "expires_at"))
    assert expires - created == timedelta(minutes=30)


def test_the_key_itself_is_never_stored(env):
    c, db, p = env
    body, _ = login(c, p)
    assert body["access_token"] not in str(db.db["auth_sessions"])


def test_session_endpoint_new_client_then_after_details(env):
    c, _, p = env
    _, auth = login(c, p)
    s = c.get("/auth/session", headers=auth).json()
    assert s["logged_in"] and s["phone"] == PHONE and s["is_new_client"] and s["client"] is None
    assert 0 < s["expires_in"] <= 1800

    cid = c.post("/clients", json=NEW_CLIENT, headers=auth).json()["id"]
    s = c.get("/auth/session", headers=auth).json()      # same session, now knows the client
    assert s["client_id"] == cid and not s["is_new_client"] and s["client"]["first_name"] == "Asha"


def test_returning_client_session_prefills(env):
    c, _, p = env
    _, auth = login(c, p)
    c.post("/clients", json=NEW_CLIENT, headers=auth)
    _, auth2 = login(c, p)                                # a later visit: OTP again
    s = c.get("/auth/session", headers=auth2).json()
    assert not s["is_new_client"] and s["client"]["email"] == "asha@example.com"


def test_no_second_otp_needed_within_the_window(env):
    """Refresh / new tab: the same key keeps working without another OTP."""
    c, _, p = env
    _, auth = login(c, p)
    for _ in range(3):
        assert c.get("/auth/session", headers=auth).status_code == 200
    assert c.post("/clients", json=NEW_CLIENT, headers=auth).status_code == 201


def test_expired_session_is_401(env):
    c, db, p = env
    _, auth = login(c, p)
    db.db["auth_sessions"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    r = c.get("/auth/session", headers=auth)
    assert r.status_code == 401 and r.json()["error"]["code"] == "session_expired"


def test_logout_ends_the_session_and_is_safe_twice(env):
    c, db, p = env
    _, auth = login(c, p)
    assert c.post("/auth/logout", headers=auth).status_code == 204
    assert c.post("/auth/logout", headers=auth).status_code == 204
    assert c.post("/auth/logout").status_code == 204
    r = c.get("/auth/session", headers=auth)
    assert r.status_code == 401 and r.json()["error"]["code"] == "session_ended"
    assert db.db["auth_sessions"][0]["revoked_at"]


@pytest.mark.parametrize("header", [None, "Bearer nonsense", "Bearer mdz_forged-key"])
def test_missing_or_unknown_key_is_401(env, header):
    c, _, _ = env
    r = c.get("/auth/session", headers={"Authorization": header} if header else {})
    assert r.status_code == 401


def test_client_details_are_owner_only(env):
    c, _, p = env
    _, auth = login(c, p)
    cid = c.post("/clients", json=NEW_CLIENT, headers=auth).json()["id"]
    assert c.get(f"/clients/{cid}").status_code == 401                 # not logged in
    assert c.get(f"/clients/{cid}", headers=auth).status_code == 200   # the owner
    _, other = login(c, p, phone="+919000000042")                      # someone else
    assert c.get(f"/clients/{cid}", headers=other).status_code == 403
    assert c.patch(f"/clients/{cid}", json={"first_name": "X"}, headers=other).status_code == 403
    assert c.patch(f"/clients/{cid}", json={"first_name": "Asha R"}, headers=auth).status_code == 200


def test_two_devices_have_separate_sessions(env):
    c, db, p = env
    _, phone_tab = login(c, p)
    _, laptop_tab = login(c, p)
    c.post("/auth/logout", headers=phone_tab)
    assert c.get("/auth/session", headers=phone_tab).status_code == 401
    assert c.get("/auth/session", headers=laptop_tab).status_code == 200
    assert len(db.db["auth_sessions"]) == 2
