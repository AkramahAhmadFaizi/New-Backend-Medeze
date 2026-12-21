"""The safety net: confirm paid bookings the browser never confirmed, free the slots of unpaid ones."""
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.errors import register_error_handlers
from app.main import warn_if_cron_secret_missing
from app.medisina import operations as ops
from app.medisina.client import MedisinaError
from app.routers import bookings as bookings_router
from app.routers import internal as internal_router
from app.schemas.payments import ConfirmOut
from app.services import bookings as bookings_svc
from app.services import confirmation, coupons as coupons_svc, reconcile
from tests.test_bookings import FakeMedisina
from tests.test_confirmation import SESSION_ID, Env as ConfirmEnv


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


class Env(ConfirmEnv):
    """The confirm environment plus an old pending session, its slot, and the reconcile modules."""
    def __init__(self, monkeypatch, pay=None, appt=None):
        super().__init__(monkeypatch, pay=pay or {"appointmentId": 99, "paymentStatus": "PENDING"})
        self.session.update(created_at=ago(10), slot_id="slot1")
        self.sb.db["therapist_slots"] = [{"id": "slot1", "status": "booked"}]
        self.med.responses[ops.GET_APPOINTMENT] = appt or {"status": "SCHEDULED", "patientTimezone": "Asia/Kolkata",
                                                          "doctorTimezone": "Asia/Kolkata"}
        for mod in (reconcile, bookings_svc, coupons_svc):
            monkeypatch.setattr(mod, "get_supabase", lambda: self.sb)
        monkeypatch.setattr(reconcile, "get_medisina", lambda: self.med)

    def paid(self):
        self.med.responses[ops.VERIFY_PAYMENT] = {"appointmentId": 99, "amount": 1500, "paymentStatus": "SUCCESS"}

    @property
    def slot(self):
        return self.sb.db["therapist_slots"][0]

    @property
    def redemption(self):
        return self.sb.db["coupon_redemptions"][0]


@pytest.fixture
def env(monkeypatch):
    return lambda **kw: Env(monkeypatch, **kw)


def test_paid_but_never_confirmed_gets_confirmed_and_emailed(env):
    e = env()
    e.paid()
    out = reconcile.reconcile_pending()
    assert out == dict(checked=1, confirmed=1, expired=0, still_pending=0, errors=0, busy=False)
    assert e.session["status"] == "confirmed" and e.redemption["status"] == "used"
    assert e.sb.db["payments"][0]["status"] == "paid"
    assert {m.to for m in e.email.sent} >= {"ravi@example.com", "asha@example.com"}   # emails went out


def test_unpaid_with_a_live_hold_is_left_alone(env):
    e = env()
    out = reconcile.reconcile_pending()
    assert out["still_pending"] == 1 and out["confirmed"] == out["expired"] == 0
    assert e.session["status"] == "pending_payment" and e.redemption["status"] == "reserved"
    assert e.slot["status"] == "booked" and e.email.sent == []


def test_cancelled_appointment_frees_the_booking_the_coupon_and_the_slot(env):
    e = env(appt={"status": "CANCELLED"})
    out = reconcile.reconcile_pending()
    assert out["expired"] == 1
    assert e.session["status"] == "cancelled" and e.redemption["status"] == "released"
    assert e.slot["status"] == "open" and e.email.sent == []


def test_cancelled_appointment_without_a_stored_order_also_expires(env):
    e = env(appt={"status": "CANCELLED"})
    e.sb.db["payments"].clear()
    assert reconcile.reconcile_pending()["expired"] == 1 and e.session["status"] == "cancelled"


def test_paid_wins_over_expired(env):
    e = env(appt={"status": "CANCELLED"})
    e.paid()
    out = reconcile.reconcile_pending()
    assert out["confirmed"] == 1 and out["expired"] == 0 and e.session["status"] == "confirmed"


def test_a_paid_looking_appointment_without_an_order_is_flagged_not_cancelled(env, caplog):
    e = env(appt={"status": "SCHEDULED"})
    e.sb.db["payments"].clear()
    with caplog.at_level(logging.WARNING):
        out = reconcile.reconcile_pending()
    assert out["still_pending"] == 1 and e.session["status"] == "pending_payment"
    assert any("no stored order id" in r.getMessage() for r in caplog.records)


def test_people_who_are_paying_right_now_are_skipped(env):
    e = env(appt={"status": "CANCELLED"})
    e.session["created_at"] = ago(1)
    assert reconcile.reconcile_pending()["checked"] == 0 and e.session["status"] == "pending_payment"


def test_free_booking_confirms(env):
    e = env(pay={"appointmentId": 99, "amount": 0, "free": True, "paymentStatus": "SUCCESS"})
    e.session["final_amount"] = "0"
    assert reconcile.reconcile_pending()["confirmed"] == 1 and e.session["status"] == "confirmed"


def test_a_second_run_changes_nothing(env):
    e = env()
    e.paid()
    reconcile.reconcile_pending()
    n = len(e.email.sent)
    assert reconcile.reconcile_pending()["checked"] == 0 and len(e.email.sent) == n


def add_second_session(e, order="ord_2", appointment=100):
    e.sb.db["sessions"].append({**e.session, "id": str(uuid4()), "medisina_appointment_id": appointment,
                                "created_at": ago(5), "slot_id": "slot2"})
    e.sb.db["therapist_slots"].append({"id": "slot2", "status": "booked"})
    e.sb.db["payments"].append({"session_id": e.sb.db["sessions"][1]["id"], "gateway_order_id": order,
                                "status": "created"})
    return e.sb.db["sessions"][1]


def test_one_broken_booking_does_not_stop_the_rest(env):
    e = env()
    second = add_second_session(e)

    def call(op, *, path_params=None, params=None, json=None, headers=None):
        e.med.calls.append((op, json))
        if op == ops.VERIFY_PAYMENT:
            if json["orderId"] == "ord_1":   # session 1: not paid
                return {"appointmentId": 99, "paymentStatus": "PENDING"}
            return {"appointmentId": 100, "amount": 1500, "paymentStatus": "SUCCESS"}
        if op == ops.GET_APPOINTMENT and path_params["id"] == 99:
            raise MedisinaError(502, "UNREACHABLE", "down")   # session 1 cannot be checked
        return {"patientTimezone": "Asia/Kolkata", "doctorTimezone": "Asia/Kolkata"}

    e.med.call = call
    out = reconcile.reconcile_pending()
    assert (out["checked"], out["errors"], out["confirmed"]) == (2, 1, 1)
    assert e.session["status"] == "pending_payment" and second["status"] == "confirmed"


def test_the_batch_is_limited(env):
    e = env()
    add_second_session(e)
    assert reconcile.reconcile_pending(limit=1)["checked"] == 1


def test_a_sweep_already_running_makes_the_next_one_do_nothing(env):
    e = env()
    assert reconcile._running.acquire(blocking=False)
    try:
        out = reconcile.reconcile_pending()
    finally:
        reconcile._running.release()
    assert out["busy"] is True and out["checked"] == 0


def test_background_sweep_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(reconcile, "reconcile_pending", boom)
    reconcile.sweep_quietly()   # must not raise


# ------------------------------------------------------------------ the timer endpoint
def timer_client(monkeypatch, secret):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "cron_secret", SecretStr(secret) if secret is not None else None)
    monkeypatch.setattr(internal_router.reconcile, "reconcile_pending",
                        lambda: dict(checked=3, confirmed=1, expired=1, still_pending=1, errors=0, busy=False))
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(internal_router.router)
    return TestClient(app)


def test_endpoint_is_off_without_a_secret(monkeypatch):
    c = timer_client(monkeypatch, None)
    assert c.post("/internal/reconcile").status_code == 404
    assert c.post("/internal/reconcile", headers={"X-Cron-Secret": ""}).status_code == 404
    assert timer_client(monkeypatch, "").post("/internal/reconcile", headers={"X-Cron-Secret": ""}).status_code == 404


def test_endpoint_rejects_a_missing_or_wrong_secret(monkeypatch):
    c = timer_client(monkeypatch, "right-secret")
    assert c.post("/internal/reconcile").status_code == 401
    assert c.post("/internal/reconcile", headers={"X-Cron-Secret": "wrong"}).status_code == 401


def test_endpoint_runs_the_sweep_with_the_right_secret(monkeypatch):
    c = timer_client(monkeypatch, "right-secret")
    r = c.post("/internal/reconcile", headers={"X-Cron-Secret": "right-secret"})
    assert r.status_code == 200 and r.json() == dict(checked=3, confirmed=1, expired=1, still_pending=1,
                                                     errors=0, busy=False)


def test_endpoint_is_hidden_from_the_docs():
    assert not any(getattr(r, "path", "").startswith("/internal") for r in internal_router.router.routes
                   if getattr(r, "include_in_schema", True))


# ------------------------------------------------------------------ every /confirm also runs the sweep
def test_a_successful_confirm_also_triggers_the_sweep(monkeypatch):
    from app.deps import require_phone_token
    from app.tokens import PhoneClaims
    sid = uuid4()
    out = ConfirmOut(session_id=sid, status="confirmed", start_at=datetime.now(timezone.utc),
                     end_at=datetime.now(timezone.utc))
    ran = []
    monkeypatch.setattr(bookings_router.service, "assert_session_owner", lambda *_: {})
    monkeypatch.setattr(bookings_router.confirmation, "confirm_booking", lambda *_: out)
    monkeypatch.setattr(bookings_router.reconcile, "sweep_quietly", lambda: ran.append(1))
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(bookings_router.router)
    app.dependency_overrides[require_phone_token] = lambda: PhoneClaims(phone="+919000000001", client_id=None)
    r = TestClient(app).post(f"/bookings/{sid}/confirm", json={"order_id": "ord_1"})
    assert r.status_code == 200 and r.json()["status"] == "confirmed" and ran == [1]


# ------------------------------------------------------------------ startup warning
def test_production_without_a_cron_secret_warns(caplog):
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        warn_if_cron_secret_missing(SimpleNamespace(app_env="production", cron_secret=None))
        warn_if_cron_secret_missing(SimpleNamespace(app_env="production", cron_secret=SecretStr("")))
        warn_if_cron_secret_missing(SimpleNamespace(app_env="production", cron_secret=SecretStr("x" * 30)))
        warn_if_cron_secret_missing(SimpleNamespace(app_env="local", cron_secret=None))
    assert len([r for r in caplog.records if "CRON_SECRET" in r.getMessage()]) == 2
