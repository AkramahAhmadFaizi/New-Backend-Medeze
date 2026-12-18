"""Payment order: handed to the browser for Cashfree checkout; never for the wrong amount or state."""
import pytest

from app.medisina import operations as ops
from app.medisina.client import MedisinaError
from app.services import payments
from tests.test_bookings import FakeMedisina
from tests.test_confirmation import SESSION_ID, Sb

ORDER = {"orderId": "ord_1", "paymentSessionId": "sess_abc", "amount": 1500, "currency": "INR",
         "appointmentId": 99, "doctorName": "Dr. A", "mockMode": False}
FREE_ORDER = {"orderId": "ord_free", "amount": 0, "free": True, "currency": "INR",
              "appointmentId": 99, "doctorName": "Dr. A"}   # no paymentSessionId


class Env:
    def __init__(self, monkeypatch, order=ORDER, key=None):
        self.sb, self.med = Sb(), FakeMedisina({ops.CREATE_PAYMENT_ORDER: order})
        self.sb.db["payments"] = []   # start empty: these tests check what the order step records
        monkeypatch.setattr(payments, "get_supabase", lambda: self.sb)
        monkeypatch.setattr(payments, "get_medisina", lambda: self.med)
        from types import SimpleNamespace
        monkeypatch.setattr(payments, "get_settings", lambda: SimpleNamespace(medisina_partner_key=key))

    @property
    def session(self):
        return self.sb.db["sessions"][0]

    @property
    def sent(self):
        """(body, headers) of the order call."""
        body = next(b for op, b in self.med.calls if op == ops.CREATE_PAYMENT_ORDER)
        headers = next(h for op, h in self.med.headers_sent if op == ops.CREATE_PAYMENT_ORDER)
        return body, headers


def test_order_is_returned_for_a_held_session(monkeypatch):
    e = Env(monkeypatch)
    out = payments.create_payment_order(SESSION_ID)
    assert (out.order_id, out.payment_session_id, out.currency, out.mock_mode, out.free) == (
        "ord_1", "sess_abc", "INR", False, False)
    assert e.sent == ({"appointmentId": 99}, None)           # no partner key: exactly the old request


def test_partner_key_sends_our_price_and_the_key(monkeypatch):
    e = Env(monkeypatch, order={**ORDER, "amount": 1200}, key="pk_test")
    e.session["final_amount"] = "1200"                        # coupon applied here
    out = payments.create_payment_order(SESSION_ID)
    assert out.amount == 1200 and out.payment_session_id == "sess_abc"
    assert e.sent == ({"appointmentId": 99, "amount": 1200.0}, {"X-Partner-Key": "pk_test"})


def test_order_is_remembered_once(monkeypatch):
    e = Env(monkeypatch)
    payments.create_payment_order(SESSION_ID)
    payments.create_payment_order(SESSION_ID)                # same order id again: no duplicate row
    assert e.sb.db["payments"] == [{
        "id": e.sb.db["payments"][0]["id"], "session_id": SESSION_ID, "gateway": "cashfree",
        "gateway_order_id": "ord_1", "amount": "1500", "currency": "INR", "status": "created"}]


def test_amount_must_match_what_the_person_was_shown(monkeypatch):
    e = Env(monkeypatch)
    e.session["final_amount"] = "1200"   # coupon applied here, Medisina still says 1500
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.code == "amount_mismatch"


def test_free_booking_has_no_checkout(monkeypatch):
    e = Env(monkeypatch, order=FREE_ORDER, key="pk_test")
    e.session["final_amount"] = "0"
    out = payments.create_payment_order(SESSION_ID)
    assert out.free is True and out.payment_session_id is None and out.amount == 0
    assert e.sent[0] == {"appointmentId": 99, "amount": 0.0}
    assert next(r for r in e.sb.db["payments"] if r["gateway_order_id"] == "ord_free")["gateway"] == "free"


def test_medisina_alone_can_never_make_a_paid_booking_free(monkeypatch):
    e = Env(monkeypatch, order=FREE_ORDER, key="pk_test")    # our total is still 1500
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.code == "amount_mismatch"


def test_paid_order_without_a_checkout_session_is_refused(monkeypatch):
    Env(monkeypatch, order={k: v for k, v in ORDER.items() if k != "paymentSessionId"})
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.status == 502 and x.value.code == "payment_unavailable"


@pytest.mark.parametrize("upstream,status,code", [
    ("INVALID_AMOUNT", 409, "amount_mismatch"),
    ("PRICING_UNAVAILABLE", 409, "pricing_unavailable"),
    ("AMOUNT_OVERRIDE_FORBIDDEN", 502, "payment_unavailable"),   # our key/login is wrong: not the customer's fault
    ("PHONE_REQUIRED", 502, "payment_unavailable"),
])
def test_medisina_order_errors_are_translated(monkeypatch, upstream, status, code):
    e = Env(monkeypatch, key="pk_test")
    e.med.responses[ops.CREATE_PAYMENT_ORDER] = MedisinaError(403, upstream, "x")
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert (x.value.status, x.value.code) == (status, code)


def test_confirmed_session_cannot_be_paid_again(monkeypatch):
    e = Env(monkeypatch)
    e.session["status"] = "confirmed"
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.status == 409 and not e.med.calls


def test_already_paid_is_a_clear_conflict(monkeypatch):
    e = Env(monkeypatch)
    e.med.responses[ops.CREATE_PAYMENT_ORDER] = MedisinaError(409, "ALREADY_PAID", "x")
    with pytest.raises(payments.AppError) as x:
        payments.create_payment_order(SESSION_ID)
    assert x.value.code == "already_paid"
