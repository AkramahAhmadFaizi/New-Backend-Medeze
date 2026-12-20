"""Booking emails: who gets what, once, in the right timezone, and never at the cost of a paid booking."""
import base64
import hashlib
import hmac
import logging
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_error_handlers
from app.integrations import email_provider
from app.integrations.email_provider import EmailProviderError
from app.main import warn_if_emails_are_off
from app.medisina import operations as ops
from app.routers import webhooks as webhooks_router
from app.services import confirmation, notifications
from tests.test_confirmation import SESSION_ID, START, Env


@pytest.fixture
def env(monkeypatch):
    return lambda **kw: Env(monkeypatch, **kw)


def kinds(e):
    return sorted(f"{r['kind']}:{r['audience']}" for r in e.sb.db["email_log"])


def test_client_and_doctor_both_get_emails(env):
    e = env()
    out = e.confirm()
    assert out.status == "confirmed" and set(out.model_dump()) == {"session_id", "status", "start_at", "end_at"}
    assert kinds(e) == ["booked:client", "booked:therapist", "receipt:client", "reminder_1h:client",
                        "reminder_1h:therapist", "reminder_24h:client", "reminder_24h:therapist"]
    assert {m.to for m in e.email.sent} == {"ravi@example.com", "asha@example.com"}
    status = {f"{r['kind']}:{r['audience']}": r["status"] for r in e.sb.db["email_log"]}
    assert status["booked:client"] == "sent" and status["reminder_1h:client"] == "scheduled"


def test_emails_have_the_time_but_no_join_link(env):
    e = env()
    e.confirm()
    booked = next(m for m in e.email.sent if m.to == "ravi@example.com" and m.subject.endswith("Session booked"))
    assert "Dr. Asha Rao" in booked.html and "Asia/Kolkata" in booked.html
    for m in e.email.sent:
        low = m.html.lower()
        assert "meet" not in low and "join" not in low and "href" not in low
    name, content = booked.attachments[0]
    assert name == "session.ics" and b"DTSTART:" in content
    assert b"LOCATION" not in content and b"URL:" not in content


def test_reminders_are_scheduled_before_the_session(env):
    e = env()
    e.confirm()
    one_h = next(m for m in e.email.sent if m.scheduled_at and "1 hour" in m.subject)
    assert one_h.scheduled_at == START - timedelta(hours=1) and not one_h.attachments


def test_reminders_more_than_29_days_out_are_skipped(env):
    e = env()
    far = datetime.now(timezone.utc) + timedelta(days=40)
    e.session["start_at"], e.session["end_at"] = far.isoformat(), (far + timedelta(minutes=50)).isoformat()
    e.confirm()
    assert not any(m.scheduled_at for m in e.email.sent)
    assert "booked:client" in kinds(e)


def test_second_confirm_sends_nothing_again(env):
    e = env()
    e.confirm()
    n = len(e.email.sent)
    e.confirm()
    assert len(e.email.sent) == n and len(e.sb.db["email_log"]) == 7


def test_free_booking_gets_no_receipt(env):
    e = env()
    e.session["final_amount"] = "0"
    e.med.responses[ops.VERIFY_PAYMENT] = {"appointmentId": 99, "amount": 0, "free": True, "paymentStatus": "SUCCESS"}
    e.confirm()
    assert "receipt:client" not in kinds(e) and "booked:client" in kinds(e)


def test_doctor_without_an_email_is_skipped_not_fatal(env):
    e = env()
    e.sb.db["therapists"][0]["email"] = None
    assert e.confirm().status == "confirmed"
    assert not any(k.endswith(":therapist") for k in kinds(e)) and "booked:client" in kinds(e)


def test_each_person_gets_their_own_timezone(env):
    e = env()
    e.med.responses[ops.GET_APPOINTMENT] = {"patientTimezone": "Asia/Kolkata", "doctorTimezone": "America/New_York"}
    e.confirm()
    to_client = next(m for m in e.email.sent if m.to == "ravi@example.com" and m.subject.endswith("Session booked"))
    to_doctor = next(m for m in e.email.sent if m.to == "asha@example.com" and m.subject.endswith("Session booked"))
    assert "Asia/Kolkata" in to_client.html and "America/New_York" in to_doctor.html


def test_bad_timezone_falls_back_to_india(env):
    e = env()
    e.med.responses[ops.GET_APPOINTMENT] = {"patientTimezone": "Mars/Base", "doctorTimezone": None}
    e.confirm()
    assert all("Asia/Kolkata" in m.html for m in e.email.sent if m.subject.endswith("Session booked"))


def test_suppressed_address_gets_nothing(env):
    e = env()
    e.sb.db["email_suppressions"].append({"email": "ravi@example.com"})
    e.confirm()
    assert all(m.to != "ravi@example.com" for m in e.email.sent)
    assert {r["status"] for r in e.sb.db["email_log"] if r["recipient"] == "ravi@example.com"} == {"suppressed"}


def test_html_in_names_is_escaped(env):
    e = env()
    e.sb.db["clients"][0]["first_name"] = "<script>x</script>"
    e.confirm()
    assert all("<script>" not in m.html for m in e.email.sent)


def test_provider_failure_never_unconfirms_and_a_retry_heals_it(env):
    e = env()
    good = e.email.send

    def down(_email):
        raise EmailProviderError("Resend 500")

    e.email.send = down
    assert e.confirm().status == "confirmed" and e.session["status"] == "confirmed"
    assert {r["status"] for r in e.sb.db["email_log"]} == {"failed"}
    e.email.send = good
    e.confirm()                                                     # retry: failed rows are sent now
    assert "failed" not in {r["status"] for r in e.sb.db["email_log"]} and e.email.sent


def test_a_database_error_in_the_email_step_never_breaks_confirm(env):
    e = env()
    e.sb.db["_fail"] = {"email_log"}                                # inserting a log row blows up
    out = e.confirm()
    assert out.status == "confirmed" and e.session["status"] == "confirmed"


def test_provider_off_sends_nothing_and_writes_nothing(env, monkeypatch):
    e = env()
    monkeypatch.setattr(confirmation, "get_settings", lambda: SimpleNamespace(email_provider="off"))
    assert e.confirm().status == "confirmed"
    assert e.email.sent == [] and e.sb.db["email_log"] == []


# ------------------------------------------------------------------ Resend webhook
def test_bounce_webhook_marks_log_and_suppresses(env):
    e = env()
    e.confirm()
    mid = e.sb.db["email_log"][0]["provider_message_id"]
    notifications.apply_webhook_event("email.bounced", mid, ["ravi@example.com"], "hard")
    assert e.sb.db["email_log"][0]["status"] == "bounced"
    assert e.sb.db["email_suppressions"][0]["email"] == "ravi@example.com"


def test_svix_signature():
    secret = "whsec_" + base64.b64encode(b"k" * 24).decode()
    body, ts = b'{"type":"email.delivered"}', str(int(time.time()))
    sig = base64.b64encode(hmac.new(b"k" * 24, f"m1.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    assert email_provider.verify_webhook(secret, "m1", ts, f"v1,{sig}", body)
    assert not email_provider.verify_webhook(secret, "m1", ts, "v1,AAAA", body)
    assert not email_provider.verify_webhook(secret, "m1", str(int(time.time()) - 9999), f"v1,{sig}", body)


def _webhook_client():
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(webhooks_router.router)
    return TestClient(app)


def test_webhook_is_off_without_a_secret(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "resend_webhook_secret", None)
    r = _webhook_client().post("/webhooks/resend", json={"type": "email.delivered", "data": {}})
    assert r.status_code == 404


def test_webhook_rejects_a_bad_signature(monkeypatch):
    class Secret:
        def get_secret_value(self):
            return "whsec_" + base64.b64encode(b"k" * 24).decode()

    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "resend_webhook_secret", Secret())
    r = _webhook_client().post(
        "/webhooks/resend", json={"type": "email.delivered", "data": {}},
        headers={"svix-id": "m", "svix-timestamp": str(int(time.time())), "svix-signature": "v1,bad"})
    assert r.status_code == 401


# ------------------------------------------------------------------ startup warning
def test_production_with_emails_off_warns(caplog):
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        warn_if_emails_are_off(SimpleNamespace(app_env="production", email_provider="off"))
        warn_if_emails_are_off(SimpleNamespace(app_env="production", email_provider="resend"))
        warn_if_emails_are_off(SimpleNamespace(app_env="local", email_provider="off"))
    assert [r.getMessage() for r in caplog.records if "EMAIL_PROVIDER" in r.getMessage()].__len__() == 1


# ------------------------------------------------------------------ copies for the team (EMAIL_ADMIN_COPY)
TEAM = ["info@medeze.me", "admin.medeze@gmail.com"]


@pytest.fixture
def team(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "email_admin_copy", " Info@Medeze.me , admin.medeze@gmail.com ,")


def team_mail(e):
    return [m for m in e.email.sent if m.to in TEAM]


def test_team_gets_the_booked_email_and_the_receipt(env, team):
    e = env()
    e.confirm()
    mails = team_mail(e)
    assert sorted((m.to, m.subject) for m in mails) == sorted(
        (to, s) for to in TEAM for s in ("[Booking] Medeze — Session booked", "[Booking] Medeze — Payment receipt"))
    booked = next(m for m in mails if "booked" in m.subject)
    assert "Dr. Asha Rao" in booked.html and "Ravi K" in booked.html and "ravi@example.com" in booked.html
    assert "Medeze team" in booked.html and "Asia/Kolkata" in booked.html
    assert all(not m.scheduled_at and not m.attachments for m in mails)      # no reminders, no calendar file


def test_client_and_doctor_still_get_theirs_when_the_team_is_copied(env, team):
    e = env()
    e.confirm()
    assert kinds(e) == ["booked:client", "booked:therapist", "receipt:client", "reminder_1h:client",
                        "reminder_1h:therapist", "reminder_24h:client", "reminder_24h:therapist"]
    assert {m.to for m in e.email.sent} == {"ravi@example.com", "asha@example.com", *TEAM}


def test_nobody_is_copied_when_the_setting_is_empty(env):
    e = env()
    e.confirm()
    assert team_mail(e) == []


def test_free_booking_copies_the_team_without_a_receipt(env, team):
    e = env()
    e.session["final_amount"] = "0"
    e.med.responses[ops.VERIFY_PAYMENT] = {"appointmentId": 99, "amount": 0, "free": True, "paymentStatus": "SUCCESS"}
    e.confirm()
    assert sorted(m.subject for m in team_mail(e)) == ["[Booking] Medeze — Session booked"] * 2


def test_repeating_confirm_does_not_copy_the_team_again(env, team):
    e = env()
    e.confirm()
    n = len(team_mail(e))
    e.confirm()
    assert len(team_mail(e)) == n == 4


def test_each_team_copy_has_its_own_idempotency_key(env, team):
    e = env()
    e.confirm()
    keys = [m.idempotency_key for m in team_mail(e)]
    assert len(keys) == len(set(keys)) == 4 and all(SESSION_ID in k and "team-" in k for k in keys)


def test_a_failing_team_copy_never_affects_the_other_emails(env, team):
    e = env()
    ok = e.email.send

    def send(email):
        if email.to in TEAM:
            raise EmailProviderError("Resend 500")
        return ok(email)

    e.email.send = send
    assert e.confirm().status == "confirmed"
    assert len(e.sb.db["email_log"]) == 7 and "sent" in {r["status"] for r in e.sb.db["email_log"]}
    assert not any(r["status"] == "failed" for r in e.sb.db["email_log"])
