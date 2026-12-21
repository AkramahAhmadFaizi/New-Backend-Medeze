"""Booking flow against a fake Medisina and a fake Supabase (no network, no .env)."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_error_handlers
from app.medisina import operations as ops
from app.medisina.client import MedisinaError
from app.routers import bookings as bookings_router
from app.routers import specialties as specialties_router
from app.services import bookings as service

CLIENT_ID = str(uuid4())
START = "2026-11-25T04:30:00Z"

DOCTOR = {"doctorId": 7, "firstName": "Asha", "lastName": "Rao", "salutation": "Dr.",
          "profilePictureUrl": None, "bio": "Hi",
          "specialties": [{"specialtyId": 2, "specialtyName": "Psychology", "isPrimary": True}]}
APPT = {"appointmentId": 99, "patientId": 5, "doctorId": 7,
        "scheduledStartAt": START, "scheduledEndAt": "2026-11-25T05:20:00.000Z",
        "holdExpiresAt": "2026-11-25T03:00:00Z", "replayed": False}


class FakeMedisina:
    def __init__(self, over=None):
        self.responses = {
            ops.GET_DOCTOR: DOCTOR, ops.CREATE_APPOINTMENT: APPT,
            ops.GET_APPOINTMENT: {"fee": 1500}, ops.CANCEL_APPOINTMENT: {},
            ops.LIST_SPECIALTIES: {"specialties": [
                {"specialtyId": 2, "specialtyName": "Psychology", "iconUrl": None, "displayOrder": 2},
                {"specialtyId": 1, "specialtyName": "Counselling", "iconUrl": None, "displayOrder": 1}]},
        }
        self.responses.update(over or {})
        self.calls = []
        self.headers_sent = []   # (op, extra headers) for every call

    def call(self, op, *, path_params=None, params=None, json=None, headers=None):
        self.calls.append((op, json))
        self.headers_sent.append((op, headers))
        r = self.responses[op]
        if isinstance(r, Exception):
            raise r
        return r

    def ops_called(self):
        return [c[0] for c in self.calls]


class Result:
    def __init__(self, data, count=None):
        self.data, self.count = data, count


class FakeTable:
    """Just enough of supabase-py's query builder, backed by lists of dicts."""
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.op, self.payload = db, name, [], "select", None

    def select(self, *_, **__):
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def update(self, row):
        self.op, self.payload = "update", row
        return self

    def eq(self, k, v):
        self.filters.append((k, v, True))
        return self

    def neq(self, k, v):
        self.filters.append((k, v, False))
        return self

    def in_(self, k, values):
        self.filters.append((k, values, "in"))
        return self

    def lt(self, k, v):
        self.filters.append((k, v, "lt"))
        return self

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _rows(self):
        def ok(r, k, v, eq):
            if eq == "in":
                return r.get(k) in v
            if eq == "lt":
                return str(r.get(k)) < str(v)
            return (str(r.get(k)) == str(v)) == eq
        return [r for r in self.db[self.name] if all(ok(r, *f) for f in self.filters)]

    def execute(self):
        if self.name in self.db.get("_fail", set()) and self.op != "select":
            raise self.db.get("_error") or RuntimeError("boom")
        if self.op == "insert":
            row = {"id": str(uuid4()), **self.payload}
            self.db[self.name].append(row)
            return Result([row])
        rows = self._rows()
        if getattr(self, "_order", None):
            col, desc = self._order
            rows = sorted(rows, key=lambda r: str(r.get(col)), reverse=desc)
        if self.op == "update":
            for r in rows:
                r.update(self.payload)
        if getattr(self, "_limit", None) is not None and self.op == "select":
            rows = rows[: self._limit]
        return Result([dict(r) for r in rows], count=len(rows))


class FakeSupabase:
    def __init__(self, fail=()):
        self.db = {"clients": [{"id": CLIENT_ID}], "therapists": [], "therapist_slots": [],
                   "sessions": [], "payments": [], "coupons": [], "coupon_redemptions": [], "_fail": set(fail)}

    def table(self, name):
        return FakeTable(self.db, name)


@pytest.fixture
def env(monkeypatch):
    def make(med=None, sb=None):
        med, sb = med or FakeMedisina(), sb or FakeSupabase()
        monkeypatch.setattr(service, "get_medisina", lambda: med)
        monkeypatch.setattr(service, "get_supabase", lambda: sb)
        monkeypatch.setattr(service.coupons, "get_supabase", lambda: sb)
        monkeypatch.setattr(service, "get_client", lambda _id: None)
        return med, sb
    return make


def body(**over):
    return {"client_id": CLIENT_ID, "doctor_id": 7, "slot_start_utc": START, **over}


def test_booking_writes_both_databases(env):
    med, sb = env()
    out = service.create_booking(service.BookingCreate(**body(concern="anxiety")))
    assert ops.CREATE_APPOINTMENT in med.ops_called()
    assert med.calls[1][1]["slotStartUtc"] == START and med.calls[1][1]["reasonForVisit"] == "anxiety"
    th = sb.db["therapists"][0]
    assert th["medisina_doctor_id"] == 7 and th["full_name"] == "Dr. Asha Rao"
    assert th["session_minutes"] == 50 and th["session_fee"] == "1500"
    assert sb.db["therapist_slots"][0]["status"] == "booked"
    s = sb.db["sessions"][0]
    assert s["medisina_appointment_id"] == 99 and s["status"] == "pending_payment"
    assert s["final_amount"] == "1500"
    assert out.medisina_appointment_id == 99 and out.medisina_doctor_id == 7


def test_new_db_failure_cancels_medisina_appointment(env):
    med, sb = env(sb=FakeSupabase(fail={"sessions"}))
    with pytest.raises(RuntimeError):
        service.create_booking(service.BookingCreate(**body()))
    assert ops.CANCEL_APPOINTMENT in med.ops_called()
    assert sb.db["therapist_slots"][0]["status"] == "open"
    assert sb.db["sessions"] == []


def test_medisina_failure_writes_nothing(env):
    med, sb = env(med=FakeMedisina({ops.CREATE_APPOINTMENT: MedisinaError(409, "SLOT_UNAVAILABLE", "x")}))
    with pytest.raises(MedisinaError):
        service.create_booking(service.BookingCreate(**body()))
    assert sb.db["therapists"] == [] and sb.db["sessions"] == []


def test_slot_already_booked_in_new_db_is_409_without_calling_medisina(env):
    med, sb = env()
    service.create_booking(service.BookingCreate(**body()))
    med.calls.clear()
    with pytest.raises(service.AppError) as e:
        service.create_booking(service.BookingCreate(**body()))
    assert e.value.status == 409 and ops.CREATE_APPOINTMENT not in med.ops_called()


def test_replayed_request_returns_existing_session(env):
    med, sb = env()
    first = service.create_booking(service.BookingCreate(**body()))
    sb.db["sessions"][0]["status"] = "cancelled"  # bypass the early slot check
    med.responses[ops.CREATE_APPOINTMENT] = {**APPT, "replayed": True}
    again = service.create_booking(service.BookingCreate(**body()))
    assert again.session_id == first.session_id and len(sb.db["sessions"]) == 1


PHONE = "+919000000001"


def api(monkeypatch, phone=PHONE, owner_phone=PHONE):
    """The bookings router with a logged-in caller. owner_phone = whose phone the client row has."""
    from types import SimpleNamespace
    from app.deps import require_phone_token
    from app.services import clients as clients_svc
    from app.tokens import PhoneClaims
    who = lambda _id: SimpleNamespace(phone=owner_phone)
    monkeypatch.setattr(service, "get_client", who)
    monkeypatch.setattr(clients_svc, "get_client", who)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(bookings_router.router)
    app.include_router(specialties_router.router)
    if phone:
        app.dependency_overrides[require_phone_token] = lambda: PhoneClaims(phone=phone, client_id=CLIENT_ID)
    return TestClient(app)


def test_endpoints(env, monkeypatch):
    env()
    from app.services import specialties as spec_service
    monkeypatch.setattr(spec_service, "get_medisina", lambda: FakeMedisina())
    c = api(monkeypatch)
    r = c.post("/bookings", json=body())
    assert r.status_code == 201, r.text
    assert c.get(f"/bookings/{r.json()['session_id']}").status_code == 200
    assert c.post("/bookings", json=body(slot_start_utc="2026-11-25T04:30:00")).status_code == 422
    assert c.post("/bookings", json=body(extra=1)).status_code == 422
    names = [s["name"] for s in c.get("/specialties").json()["specialties"]]
    assert names == ["Counselling", "Psychology"]


def test_every_booking_route_needs_login(env, monkeypatch):
    env()
    c = api(monkeypatch, phone=None)          # no Bearer token
    sid = uuid4()
    for call in (lambda: c.post("/bookings", json=body()),
                 lambda: c.get(f"/bookings/{sid}"),
                 lambda: c.post(f"/bookings/{sid}/confirm", json={"order_id": "x"}),
                 lambda: c.post(f"/bookings/{sid}/payment-order")):
        r = call()
        assert r.status_code == 401 and r.json()["error"]["code"] == "missing_token"


def test_cannot_book_for_someone_elses_client(env, monkeypatch):
    med, sb = env()
    c = api(monkeypatch, phone="+919000000002", owner_phone=PHONE)   # caller is not the client's owner
    r = c.post("/bookings", json=body())
    assert r.status_code == 403 and not med.calls and sb.db["sessions"] == []


def test_cannot_touch_someone_elses_booking(env, monkeypatch):
    env()
    mine = api(monkeypatch)
    sid = mine.post("/bookings", json=body()).json()["session_id"]
    other = api(monkeypatch, phone="+919000000002", owner_phone=PHONE)
    for r in (other.get(f"/bookings/{sid}"),
              other.post(f"/bookings/{sid}/confirm", json={"order_id": "x"}),
              other.post(f"/bookings/{sid}/payment-order")):
        assert r.status_code == 403 and r.json()["error"]["code"] == "not_your_booking"
    assert mine.get(f"/bookings/{uuid4()}").status_code == 404


def test_idempotency_key_is_unique_per_booking_and_stable_for_a_retry(env, monkeypatch):
    med, sb = env()
    c = api(monkeypatch)
    keys = []

    def booked_key():
        sb.db["sessions"].clear(); sb.db["therapist_slots"].clear()      # free the slot for the next try
        return [h for op, h in med.headers_sent if op == ops.CREATE_APPOINTMENT][-1]["Idempotency-Key"]

    c.post("/bookings", json=body()); keys.append(booked_key())
    c.post("/bookings", json=body()); keys.append(booked_key())
    assert keys[0] != keys[1]                                           # no browser key: fresh each time
    c.post("/bookings", json=body(), headers={"Idempotency-Key": "click-1"}); k1 = booked_key()
    c.post("/bookings", json=body(), headers={"Idempotency-Key": "click-1"}); k2 = booked_key()
    assert k1 == k2 and k1 not in keys                                  # same click -> same key
    assert service._idempotency_key(uuid4(), "click-1") != service._idempotency_key(uuid4(), "click-1")
    assert c.post("/bookings", json=body(), headers={"Idempotency-Key": "x" * 129}).status_code == 422


@pytest.mark.parametrize("amount,discount,expected_final", [
    ("1500", "300", "1200"),      # normal coupon: untouched
    ("1500", "1499", "1"),        # exactly 1 rupee left: still paid
    ("1", "0.20", "0"),           # 0.80 would be left -> free
    ("1.10", "0.22", "0"),        # 0.88 would be left -> free
    ("1500", "1499.50", "0"),     # 0.50 left -> free
    ("1500", "1500", "0"),        # already free
])
def test_a_total_below_one_rupee_becomes_free(amount, discount, expected_final):
    from decimal import Decimal
    from app.services import coupons
    amount, discount = Decimal(amount), Decimal(discount)
    adjusted = coupons._free_if_below_minimum(amount, discount)
    assert amount - adjusted == Decimal(expected_final)


def test_coupon_bigger_than_the_price_is_free_never_negative():
    from decimal import Decimal
    from datetime import datetime, timezone
    from uuid import uuid4
    from app.schemas.coupons import CouponRow
    from app.services import coupons
    flat = CouponRow(id=uuid4(), code="FORTESTONLY101", discount_type="flat", discount_value=Decimal("101"),
                     max_discount=None, min_amount=Decimal("0"), valid_from=datetime.now(timezone.utc),
                     valid_to=None, max_uses_total=None, max_uses_per_client=1, first_session_only=False,
                     therapist_id=None, is_active=True)
    discount = coupons.compute_discount(flat, Decimal("1"))
    assert discount == Decimal("1.00") and Decimal("1") - discount == 0          # capped at the price
