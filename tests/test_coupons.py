"""Unit tests for coupon math and input validation (no DB needed)."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.coupons import CouponCheck, CouponRow
from app.services.coupons import compute_discount


def coupon(**kw) -> CouponRow:
    base = dict(
        id=uuid4(), code="X", discount_type="percent", discount_value=Decimal("20"),
        max_discount=None, min_amount=Decimal("0"),
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc), valid_to=None,
        max_uses_total=None, max_uses_per_client=1, first_session_only=False,
        therapist_id=None, is_active=True,
    )
    base.update(kw)
    return CouponRow(**base)


@pytest.mark.parametrize("kw, amount, expected", [
    ({}, "1500", "300.00"),                                    # plain percent
    ({"max_discount": Decimal("250")}, "1500", "250.00"),      # percent capped
    ({"discount_value": Decimal("12.5")}, "99.99", "12.50"),   # rounds half up
    ({"discount_type": "flat", "discount_value": Decimal("200")}, "1500", "200.00"),
    ({"discount_type": "flat", "discount_value": Decimal("200")}, "150", "150.00"),  # never below 0
])
def test_compute_discount(kw, amount, expected):
    assert compute_discount(coupon(**kw), Decimal(amount)) == Decimal(expected)


def test_check_normalizes_code():
    c = CouponCheck(code="  welcome20 ", client_id=uuid4(), amount="1500")
    assert c.code == "WELCOME20"


@pytest.mark.parametrize("bad", [
    {"amount": "0"},
    {"amount": "-5"},
    {"amount": "1.234"},
    {"client_id": "not-a-uuid"},
    {"discount_amount": "1500"},  # unknown field
])
def test_check_rejects(bad):
    body = {"code": "WELCOME20", "client_id": str(uuid4()), "amount": "1500"} | bad
    with pytest.raises(ValidationError):
        CouponCheck(**body)


# ---- POST /coupons/check and booking with a coupon (fake Supabase + fake Medisina) ----
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from postgrest.exceptions import APIError  # noqa: E402

from app.errors import register_error_handlers  # noqa: E402
from app.medisina import operations as ops  # noqa: E402
from app.routers import coupons as coupons_router  # noqa: E402
from app.services import bookings as booking_service  # noqa: E402
from app.services import coupons as coupon_service  # noqa: E402
from tests.test_bookings import CLIENT_ID, START, FakeMedisina, FakeSupabase  # noqa: E402

WELCOME20 = {  # 20% off, capped at 250, once per client (like db/seed/coupons_local.sql)
    "id": str(uuid4()), "code": "WELCOME20", "discount_type": "percent", "discount_value": "20",
    "max_discount": "250", "min_amount": "0", "valid_from": "2026-01-01T00:00:00+00:00",
    "valid_to": None, "max_uses_total": None, "max_uses_per_client": 1,
    "first_session_only": False, "therapist_id": None, "is_active": True,
}


@pytest.fixture
def db(monkeypatch):
    sb = FakeSupabase()
    sb.db["coupons"].append(dict(WELCOME20))
    med = FakeMedisina()  # appointment fee 1500
    monkeypatch.setattr(coupon_service, "get_supabase", lambda: sb)
    monkeypatch.setattr(booking_service, "get_supabase", lambda: sb)
    monkeypatch.setattr(booking_service, "get_medisina", lambda: med)
    monkeypatch.setattr(booking_service, "get_client", lambda _id: None)
    return sb, med


def book(**over):
    return booking_service.create_booking(booking_service.BookingCreate(
        client_id=CLIENT_ID, doctor_id=7, slot_start_utc=START, **over))


def test_check_endpoint_previews_price(db):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(coupons_router.router)
    c = TestClient(app)
    r = c.post("/coupons/check", json={"code": "welcome20", "client_id": CLIENT_ID,
                                       "amount": "1500", "doctor_id": 7})
    assert r.status_code == 200, r.text
    assert r.json()["discount_amount"] == "250.00" and r.json()["final_amount"] == "1250.00"
    r = c.post("/coupons/check", json={"code": "NOPE", "client_id": CLIENT_ID, "amount": "1500"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "coupon_not_found"


def test_booking_applies_coupon_on_medisina_fee(db):
    sb, _ = db
    out = book(coupon_code="welcome20")
    assert (out.list_price, out.discount_amount, out.final_amount) == \
        (Decimal("1500"), Decimal("250"), Decimal("1250"))
    assert out.coupon_code == "WELCOME20"
    (red,) = sb.db["coupon_redemptions"]
    assert red["status"] == "reserved" and red["session_id"] == str(out.session_id)
    assert red["discount_amount"] == "250.00"


def test_booking_without_coupon_has_no_discount(db):
    sb, _ = db
    out = book()
    assert out.discount_amount == 0 and out.final_amount == Decimal("1500")
    assert sb.db["coupon_redemptions"] == []


def test_second_use_by_same_client_is_rejected_and_rolled_back(db):
    sb, med = db
    book(coupon_code="WELCOME20")
    sb.db["sessions"][0]["status"] = "cancelled"  # free the slot so only the coupon can fail
    med.calls.clear()
    with pytest.raises(booking_service.AppError) as e:
        book(coupon_code="WELCOME20")
    assert e.value.code == "client_limit_reached"
    assert ops.CANCEL_APPOINTMENT in med.ops_called()      # Medisina hold released
    assert len(sb.db["coupon_redemptions"]) == 1


def test_db_limit_trigger_maps_to_422_and_cancels_session(db):
    sb, med = db
    sb.db["_fail"] = {"coupon_redemptions"}
    sb.db["_error"] = APIError({"code": "23514", "message": "limit reached"})
    with pytest.raises(booking_service.AppError) as e:
        book(coupon_code="WELCOME20")
    assert e.value.code == "coupon_exhausted"
    assert sb.db["sessions"][0]["status"] == "cancelled"
    assert ops.CANCEL_APPOINTMENT in med.ops_called()


# ---- a total below 1 rupee becomes a free booking ----
FORTEST101 = {**WELCOME20, "id": str(uuid4()), "code": "FORTESTONLY101", "discount_type": "flat",
              "discount_value": "101", "max_discount": None, "max_uses_per_client": 50}


def test_coupon_bigger_than_the_fee_makes_a_free_booking(db):
    sb, med = db
    sb.db["coupons"].append(dict(FORTEST101))
    med.responses[ops.GET_APPOINTMENT] = {"fee": 1}            # the Rs 1 test doctor
    out = book(coupon_code="fortestonly101")
    assert (out.list_price, out.discount_amount, out.final_amount) == (Decimal("1"), Decimal("1"), Decimal("0"))
    assert Decimal(sb.db["sessions"][0]["final_amount"]) == 0   # never negative
    assert sb.db["coupon_redemptions"][0]["discount_amount"] == "1.00"


def test_percent_coupon_that_leaves_under_a_rupee_makes_a_free_booking(db):
    sb, med = db
    med.responses[ops.GET_APPOINTMENT] = {"fee": 1}            # 20% of 1 leaves 0.80 -> free
    out = book(coupon_code="welcome20")
    assert out.final_amount == Decimal("0") and out.discount_amount == Decimal("1")


def test_check_endpoint_shows_free_for_a_tiny_total(db):
    sb, _ = db
    sb.db["coupons"].append(dict(FORTEST101))
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(coupons_router.router)
    r = TestClient(app).post("/coupons/check", json={"code": "FORTESTONLY101", "client_id": CLIENT_ID,
                                                     "amount": "1"})
    assert r.status_code == 200, r.text
    assert r.json()["final_amount"] == "0.00" and r.json()["discount_amount"] == "1.00"
