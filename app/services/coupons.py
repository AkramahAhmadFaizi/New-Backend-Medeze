"""Business logic for coupons. Routers call these; these call Supabase.

Two users of the same rules:
  - check_coupon(): POST /coupons/check. READ-ONLY preview of the discounted price.
  - validate() + reserve(): booking. Recomputes the discount on the server's own price
    (never the client's) and records a coupon_redemptions row for the session.
The real guarantee against over-use is the DB trigger on coupon_redemptions
(enforce_coupon_redemption_limits): reserve() turns its rejection into a 422.
"""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from postgrest.exceptions import APIError

from app.db import get_supabase
from app.errors import AppError
from app.schemas.coupons import COUPON_COLUMNS, CouponCheck, CouponCheckOut, CouponRow

CENT = Decimal("0.01")
MIN_PAID = Decimal("1")   # smallest amount Cashfree can charge

# Sessions that count as "the client already had a session" for first_session_only.
_BOOKED_STATUSES = ("confirmed", "completed", "no_show")


def _reject(code: str, message: str) -> AppError:
    return AppError(422, code, message)


def _get_coupon(code: str) -> CouponRow:
    res = (
        get_supabase().table("coupons")
        .select(COUPON_COLUMNS).eq("code", code).limit(1).execute()
    )
    if not res.data:
        raise AppError(404, "coupon_not_found", f"Coupon '{code}' does not exist.")
    return CouponRow.model_validate(res.data[0])


def _client_exists(client_id: str) -> bool:
    res = get_supabase().table("clients").select("id").eq("id", client_id).limit(1).execute()
    return bool(res.data)


def _active_redemptions(coupon_id: str, client_id: Optional[str] = None) -> int:
    """Reserved + used redemptions. Released ones give the use back."""
    q = (
        get_supabase().table("coupon_redemptions")
        .select("id", count="exact", head=True)
        .eq("coupon_id", coupon_id).neq("status", "released")
    )
    if client_id:
        q = q.eq("client_id", client_id)
    return q.execute().count or 0


def _has_booked_session(client_id: str) -> bool:
    res = (
        get_supabase().table("sessions")
        .select("id").eq("client_id", client_id)
        .in_("status", list(_BOOKED_STATUSES)).limit(1).execute()
    )
    return bool(res.data)


def _therapist_for_doctor(doctor_id: Optional[int]) -> Optional[str]:
    """Our therapists.id for a Medisina doctor id (None if never synced yet)."""
    if doctor_id is None:
        return None
    res = (get_supabase().table("therapists").select("id")
           .eq("medisina_doctor_id", doctor_id).limit(1).execute())
    return str(res.data[0]["id"]) if res.data else None


def compute_discount(coupon: CouponRow, amount: Decimal) -> Decimal:
    """Pure math, no DB. Never discounts more than the amount itself."""
    if coupon.discount_type == "percent":
        discount = amount * coupon.discount_value / 100
        if coupon.max_discount is not None:
            discount = min(discount, coupon.max_discount)
    else:  # flat
        discount = coupon.discount_value
    return min(discount, amount).quantize(CENT, rounding=ROUND_HALF_UP)


def validate(code: str, client_id: str, amount: Decimal,
             therapist_id: Optional[str]) -> tuple[CouponRow, Decimal]:
    """Every rule a coupon must pass right now. Returns the coupon and its discount on `amount`."""
    coupon = _get_coupon(code)
    now = datetime.now(timezone.utc)

    # Cheapest checks first; DB counts last.
    if not coupon.is_active:
        raise _reject("coupon_inactive", "This coupon is no longer active.")
    if now < coupon.valid_from:
        raise _reject("coupon_not_started", "This coupon is not valid yet.")
    if coupon.valid_to is not None and now >= coupon.valid_to:
        raise _reject("coupon_expired", "This coupon has expired.")
    if amount < coupon.min_amount:
        raise _reject(
            "below_min_amount",
            f"This coupon needs a minimum amount of {coupon.min_amount}.",
        )
    if coupon.therapist_id is not None and therapist_id != str(coupon.therapist_id):
        raise _reject("wrong_therapist", "This coupon is not valid for this therapist.")

    if not _client_exists(client_id):
        raise AppError(404, "client_not_found", "Client not found.")
    if coupon.first_session_only and _has_booked_session(client_id):
        raise _reject("first_session_only", "This coupon is only valid on a first session.")

    coupon_id = str(coupon.id)
    if coupon.max_uses_total is not None and _active_redemptions(coupon_id) >= coupon.max_uses_total:
        raise _reject("coupon_exhausted", "This coupon has been fully redeemed.")
    if _active_redemptions(coupon_id, client_id) >= coupon.max_uses_per_client:
        raise _reject("client_limit_reached", "You have already used this coupon.")

    amount = amount.quantize(CENT)
    return coupon, _free_if_below_minimum(amount, compute_discount(coupon, amount))


def _free_if_below_minimum(amount: Decimal, discount: Decimal) -> Decimal:
    """Cashfree cannot charge less than 1 rupee, so a total is either 0 (free) or at least 1.
    If a coupon would leave less than 1 rupee, it makes the booking free instead."""
    return amount if 0 < amount - discount < MIN_PAID else discount


def check_coupon(data: CouponCheck) -> CouponCheckOut:
    amount = data.amount.quantize(CENT)
    coupon, discount = validate(data.code, str(data.client_id), amount,
                                _therapist_for_doctor(data.doctor_id))
    return CouponCheckOut(
        code=coupon.code,
        discount_type=coupon.discount_type,
        discount_value=coupon.discount_value.quantize(CENT),
        amount=amount,
        discount_amount=discount,
        final_amount=amount - discount,
    )


def reserve(coupon: CouponRow, client_id: str, session_id: str, discount: Decimal) -> None:
    """Record the coupon's use for this session. The DB trigger has the final say on limits."""
    try:
        get_supabase().table("coupon_redemptions").insert({
            "coupon_id": str(coupon.id), "client_id": client_id, "session_id": session_id,
            "discount_amount": str(discount), "status": "reserved",
        }).execute()
    except APIError as e:
        if e.code == "23514":  # check_violation raised by enforce_coupon_redemption_limits
            raise _reject("coupon_exhausted",
                          "This coupon has just been used up. Please book without it.") from e
        raise


def release(session_id: str) -> None:
    """Give the use back (booking rolled back or cancelled)."""
    (get_supabase().table("coupon_redemptions").update({"status": "released"})
     .eq("session_id", session_id).neq("status", "released").execute())
