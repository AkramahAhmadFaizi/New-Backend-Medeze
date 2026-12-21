"""Confirm flow: payment check, status change, coupon use, idempotency."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_error_handlers
from app.integrations.email_provider import FakeEmailProvider
from app.medisina import operations as ops
from app.routers import bookings as bookings_router
from app.schemas.payments import BookingConfirm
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
        self.db["coupon_redemptions"] = [{"session_id": SESSION_ID, "status": "reserved"}]
        self.db["payments"] = [{"session_id": SESSION_ID, "gateway_order_id": "ord_1", "status": "created"}]
        self.db["sessions"] = [{
            "id": SESSION_ID, "client_id": "c1", "therapist_id": "t1", "status": "pending_payment",
            "start_at": START.isoformat(), "end_at": (START + timedelta(minutes=50)).isoformat(),
            "final_amount": "1500", "medisina_appointment_id": 99}]


class Env:
    def __init__(self, monkeypatch, pay=None):
        self.sb, self.email = Sb(), FakeEmailProvider()
        self.med = FakeMedisina({
            ops.VERIFY_PAYMENT: pay or {"transactionId": 1, "appointmentId": 99, "amount": 1500,
                                        "paymentStatus": "SUCCESS"},
            ops.GET_APPOINTMENT: {"patientTimezone": "Asia/Kolkata", "doctorTimezone": "Asia/Kolkata"}})
        for mod in (confirmation, notifications):
            monkeypatch.setattr(mod, "get_supabase", lambda: self.sb)
        monkeypatch.setattr(confirmation, "get_medisina", lambda: self.med)
        monkeypatch.setattr(notifications, "get_email_provider", lambda: self.email)

    def confirm(self):
        return confirmation.confirm_booking(SESSION_ID, BookingConfirm(order_id="ord_1"))

    @property
    def session(self):
        return self.sb.db["sessions"][0]


@pytest.fixture
def env(monkeypatch):
    return lambda **kw: Env(monkeypatch, **kw)


def test_confirm_marks_session_confirmed_and_coupon_used(env):
    e = env()
    out = e.confirm()
    assert e.session["status"] == "confirmed"
    assert out.status == "confirmed" and str(out.session_id) == SESSION_ID
    assert out.end_at - out.start_at == timedelta(minutes=50)
    assert e.sb.db["coupon_redemptions"][0]["status"] == "used"
    assert set(out.model_dump()) == {"session_id", "status", "start_at", "end_at"}


def test_confirm_twice_is_safe(env):
    e = env()
    e.confirm()
    e.med.responses[ops.VERIFY_PAYMENT] = {"appointmentId": 99, "paymentStatus": "FAILED"}
    assert e.confirm().status == "confirmed"      # already confirmed: payment is not re-checked
    assert e.session["status"] == "confirmed"


def test_payment_not_success_is_402_and_changes_nothing(env):
    e = env(pay={"appointmentId": 99, "paymentStatus": "PENDING"})
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 402 and e.session["status"] == "pending_payment"
    assert e.sb.db["coupon_redemptions"][0]["status"] == "reserved"


def test_order_for_another_appointment_is_403(env):
    e = env(pay={"appointmentId": 12345, "paymentStatus": "SUCCESS"})
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 403 and e.session["status"] == "pending_payment"


def test_cancelled_session_cannot_be_confirmed(env):
    e = env()
    e.session["status"] = "cancelled"
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 409


def test_confirm_marks_the_payment_row_paid(env):
    e = env()
    e.confirm()
    assert e.sb.db["payments"][0]["status"] == "paid"


def test_amount_paid_must_match_our_price(env):
    e = env(pay={"appointmentId": 99, "amount": 3000, "paymentStatus": "SUCCESS"})   # full fee, we asked 1500
    with pytest.raises(confirmation.AppError) as x:
        e.confirm()
    assert x.value.status == 409 and x.value.code == "amount_mismatch"
    assert e.session["status"] == "pending_payment" and e.sb.db["payments"][0]["status"] == "created"


def test_free_order_confirms_only_when_our_total_is_zero(env):
    free = {"appointmentId": 99, "amount": 0, "free": True, "paymentStatus": "SUCCESS"}
    e = env(pay=free)
    e.session["final_amount"] = "0"
    assert e.confirm().status == "confirmed"                 # our total is 0: fine
    e2 = env(pay={**free, "amount": 1500})                   # "free" flag on a 1500 booking: refused
    with pytest.raises(confirmation.AppError) as x:
        e2.confirm()
    assert x.value.code == "amount_mismatch" and e2.session["status"] == "pending_payment"


def test_confirm_endpoint_validation():
    from app.deps import require_phone_token
    from app.tokens import PhoneClaims
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(bookings_router.router)
    app.dependency_overrides[require_phone_token] = lambda: PhoneClaims(phone="+919000000001", client_id=None)
    c = TestClient(app)
    assert c.post(f"/bookings/{uuid4()}/confirm", json={}).status_code == 422
    assert c.post(f"/bookings/{uuid4()}/confirm", json={"order_id": "x", "status": "confirmed"}).status_code == 422
