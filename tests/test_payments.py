"""Payment order: handed to the browser for Cashfree checkout; never for the wrong amount or state."""
import pytest

from app.medisina import operations as ops
from app.medisina.client import MedisinaError
from app.services import payments
from tests.test_bookings import FakeMedisina
from tests.test_confirmation import SESSION_ID, Sb

ORDER = {"orderId": "ord_1", "paymentSessionId": "sess_abc", "amount": 1500, "currency": "INR",
         "appointmentId": 99, "doctorName": "Dr. A", "mockMode": False}


class Env:
    def __init__(self, monkeypatch, order=ORDER):
        self.sb, self.med = Sb(), FakeMedisina({ops.CREATE_PAYMENT_ORDER: order})
        monkeypatch.setattr(payments, "get_supabase", lambda: self.sb)
        monkeypatch.setattr(payments, "get_medisina", lambda: self.med)

    @property
    def session(self):
        return self.sb.db["sessions"][0]


def test_order_is_returned_for_a_held_session(monkeypatch):
    e = Env(monkeypatch)
    out = payments.create_payment_order(SESSION_ID)
    assert (out.order_id, out.payment_session_id, out.currency, out.mock_mode) == ("ord_1", "sess_abc", "INR", False)
    assert e.med.calls == [(ops.CREATE_PAYMENT_ORDER, {"appointmentId": 99})]


def test_confirmed_session_cannot_be_paid_again(monkeypatch):
    e = Env(monkeypatch)
    e.session["status"] = "confirmed"
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.status == 409 and not e.med.calls


def test_amount_must_match_what_the_person_was_shown(monkeypatch):
    e = Env(monkeypatch)
    e.session["final_amount"] = "1200"   # coupon applied here, Medisina still says 1500
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.code == "amount_mismatch"


def test_already_paid_is_a_clear_conflict(monkeypatch):
    e = Env(monkeypatch)
    e.med.responses[ops.CREATE_PAYMENT_ORDER] = MedisinaError(409, "ALREADY_PAID", "x")
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.code == "already_paid"
