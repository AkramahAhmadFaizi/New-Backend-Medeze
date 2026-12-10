"""Confirm flow: payment check, Meet link, emails, idempotency, Resend webhook."""
import base64
import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_error_handlers
from app.integrations import email_provider
from app.integrations.email_provider import FakeEmailProvider
from app.integrations.meet_provider import FakeMeetProvider, MeetProviderError
from app.medisina import operations as ops
from app.routers import bookings as bookings_router
from app.routers import webhooks as webhooks_router
from app.schemas.notifications import BookingConfirm
from app.services import confirmation, notifications
from tests.test_bookings import FakeMedisina, FakeSupabase

SESSION_ID = str(uuid4())
START = datetime.now(timezone.utc) + timedelta(days=3)


class Sb(FakeSupabase):
    def __init__(self):
        super().__init__()
        self.db.update({"email_log": [], "email_suppressions": []})
        self.db["clients"] = [{"id": "c1", "first_name": "Ravi", "last_name": "K", "email": "ravi@example.com"}]
        self.db["therapists"] = [{"id": "t1", "full_name": "Dr. Asha Rao", "email": "asha@example.com"}]
        self.db["sessions"] = [{
            "id": SESSION_ID, "client_id": "c1", "therapist_id": "t1", "status": "pending_payment",
            "start_at": START.isoformat(), "end_at": (START + timedelta(minutes=50)).isoformat(),
            "final_amount": "1500", "meeting_link": None, "medisina_appointment_id": 99}]


class Env:
    def __init__(self, monkeypatch, pay=None):
        self.sb, self.email, self.meet = Sb(), FakeEmailProvider(), FakeMeetProvider()
        self.med = FakeMedisina({
            ops.VERIFY_PAYMENT: pay or {"transactionId": 1, "appointmentId": 99, "amount": 1500,
                                        "paymentStatus": "SUCCESS"},
            ops.GET_APPOINTMENT: {"patientTimezone": "Asia/Kolkata"}})
        for mod in (confirmation, notifications):
            monkeypatch.setattr(mod, "get_supabase", lambda: self.sb)
        monkeypatch.setattr(confirmation, "get_medisina", lambda: self.med)
        monkeypatch.setattr(confirmation, "get_meet_provider", lambda: self.meet)
        monkeypatch.setattr(notifications, "get_email_provider", lambda: self.email)

    def confirm(self):
        return confirmation.confirm_booking(SESSION_ID, BookingConfirm(order_id="ord_1"))

    @property
    def session(self):
        return self.sb.db["sessions"][0]


@pytest.fixture
def env(monkeypatch):
    return lambda **kw: Env(monkeypatch, **kw)


def test_confirm_creates_meet_link_and_sends_emails(env):
    e = env()
    out = e.confirm()
    assert e.session["status"] == "confirmed"
    assert out.meeting_link and out.meeting_link.startswith("https://meet.google.com/")
    assert e.session["meeting_link"] == out.meeting_link and e.session["google_event_id"]
    assert sorted(out.emails) == [
        "booked:client", "booked:therapist", "receipt:client", "reminder_1h:client",
        "reminder_1h:therapist", "reminder_24h:client", "reminder_24h:therapist"]
    assert out.emails["booked:client"] == "sent" and out.emails["reminder_1h:client"] == "scheduled"
    booked = next(m for m in e.email.sent if m.subject.endswith("Session booked") and m.to == "ravi@example.com")
    assert out.meeting_link in booked.html and booked.attachments[0][0] == "session.ics"
    reminder = next(m for m in e.email.sent if m.scheduled_at and "1 hour" in m.subject)
    assert reminder.scheduled_at == START - timedelta(hours=1) and out.meeting_link in reminder.html
    assert not reminder.attachments


def test_confirm_twice_sends_nothing_again(env):
    e = env()
    e.confirm()
    n, link = len(e.email.sent), e.session["meeting_link"]
    e.confirm()
    assert len(e.email.sent) == n and e.session["meeting_link"] == link and len(e.meet.created) == 1


def test_payment_not_success_is_402_and_changes_nothing(env):
    e = env(pay={"appointmentId": 99, "paymentStatus": "PENDING"})
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 402 and e.session["status"] == "pending_payment" and not e.email.sent


def test_order_for_another_appointment_is_403(env):
    e = env(pay={"appointmentId": 12345, "paymentStatus": "SUCCESS"})
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 403 and e.session["status"] == "pending_payment"


def test_meet_failure_keeps_session_confirmed_and_retry_fixes_it(env):
    e = env()
    ok = e.meet.create

    def down(*a, **k):
        raise MeetProviderError("down")

    e.meet.create = down
    out = e.confirm()
    assert e.session["status"] == "confirmed" and out.meeting_link is None
    assert "Your joining link will be shared" in e.email.sent[0].html
    e.meet.create = ok
    assert e.confirm().meeting_link  # second call creates the link


def test_cancelled_session_cannot_be_confirmed(env):
    e = env()
    e.session["status"] = "cancelled"
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 409


def test_suppressed_address_gets_nothing(env):
    e = env()
    e.sb.db["email_suppressions"].append({"email": "ravi@example.com"})
    out = e.confirm()
    assert out.emails["booked:client"] == "suppressed"
    assert all(m.to != "ravi@example.com" for m in e.email.sent)


def test_html_in_names_is_escaped(env):
    e = env()
    e.sb.db["clients"][0]["first_name"] = "<script>x</script>"
    e.confirm()
    assert all("<script>" not in m.html for m in e.email.sent)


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


def test_webhook_endpoint_rejects_bad_signature(monkeypatch):
    class Secret:
        def get_secret_value(self):
            return "whsec_" + base64.b64encode(b"k" * 24).decode()

    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "resend_webhook_secret", Secret())
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(webhooks_router.router)
    r = TestClient(app).post(
        "/webhooks/resend", json={"type": "email.delivered", "data": {}},
        headers={"svix-id": "m", "svix-timestamp": str(int(time.time())), "svix-signature": "v1,bad"})
    assert r.status_code == 401


def test_confirm_endpoint_validation():
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(bookings_router.router)
    c = TestClient(app)
    assert c.post(f"/bookings/{uuid4()}/confirm", json={}).status_code == 422
    assert c.post(f"/bookings/{uuid4()}/confirm", json={"order_id": "x", "status": "confirmed"}).status_code == 422
