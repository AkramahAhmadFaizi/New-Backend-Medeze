"""Registry of every Medisina endpoint this app calls.

Services never type a Medisina URL themselves: they pass one of these to
client.call(). That way `python portal-backend/contract.py check` can check
every endpoint we depend on against the live contract in one go.

To call a new Medisina endpoint:
  1. Find it in the contract: `python portal-backend/contract.py show "/doctors/{id}"`
  2. Add an Op below and add it to ALL_OPS.
  3. Run `python portal-backend/contract.py check` to confirm it matches.

Example:
    SEARCH_DOCTORS = Op("GET", "/doctors/search", query=("q", "city", "limit", "offset"))
    GET_DOCTOR     = Op("GET", "/doctors/{id}")
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Op:
    method: str                      # "GET", "POST", ...
    path: str                        # exactly as in the contract, e.g. "/doctors/{id}"
    auth: bool = True                # send Authorization: Bearer <token>
    query: tuple[str, ...] = field(default=())  # query params we send (checked against the contract)


# ---- Auth (used internally by client.py) ----
LOGIN = Op("POST", "/auth/login", auth=False)
REFRESH = Op("POST", "/auth/refresh", auth=False)

# ---- Specialties ----
LIST_SPECIALTIES = Op("GET", "/specialties")

# ---- Doctors ----
GET_DOCTOR = Op("GET", "/doctors/{id}")
# Public composite profile; its `pricings` list holds the per-mode consultation fees.
GET_DOCTOR_FULL = Op("GET", "/doctors/{doctorId}/full")
SEARCH_DOCTORS = Op(
    "GET",
    "/doctors/search",
    query=("q", "specialtyId", "city", "language", "limit", "offset"),
)

# ---- Appointments ----
GET_AVAILABLE_SLOTS = Op(
    "GET",
    "/appointments/doctors/{id}/available-slots",
    query=("date",),
)

CREATE_APPOINTMENT = Op("POST", "/appointments")
GET_APPOINTMENT = Op("GET", "/appointments/{id}")
CANCEL_APPOINTMENT = Op("DELETE", "/appointments/{id}")

# ---- Payments ----
# Body {"orderId"}; returns paymentStatus (PENDING/SUCCESS/FAILED/...), amount, and free:true
# for free orders (answered from Medisina's DB). On SUCCESS the old backend moves the
# appointment to SCHEDULED (see docs/20261124_database-sync_mohdumar178.md).
VERIFY_PAYMENT = Op("POST", "/payments/verify")
# Body {"appointmentId"} (+ "amount" and header X-Partner-Key for partners: the price after OUR
# coupon; 0 = free booking, else 1..first-visit fee). Returns orderId + paymentSessionId (what
# Cashfree's checkout needs; absent when free:true), amount, currency, mockMode.
CREATE_PAYMENT_ORDER = Op("POST", "/payments/orders")

# ---- Add new operations below, one per Medisina endpoint you need ----


ALL_OPS: list[Op] = [
    LOGIN, REFRESH, LIST_SPECIALTIES, GET_DOCTOR, GET_DOCTOR_FULL, SEARCH_DOCTORS,
    GET_AVAILABLE_SLOTS, CREATE_APPOINTMENT, GET_APPOINTMENT, CANCEL_APPOINTMENT,
    VERIFY_PAYMENT, CREATE_PAYMENT_ORDER,
]
