"""Confirm a paid booking.

    POST /bookings/{id}/confirm {order_id}
      1. ask Medisina to verify the Cashfree order (POST /payments/verify)   -> SUCCESS or stop
      2. sessions.status pending_payment -> confirmed                        -> new DB
      3. the coupon reserved at booking (if any) becomes "used"

Calling it again is safe: once the session is confirmed, nothing is verified or changed again.
"""
import logging
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from app.db import get_supabase
from app.errors import AppError
from app.medisina import operations as ops
from app.medisina.client import get_medisina
from app.schemas.payments import BookingConfirm, ConfirmOut

log = logging.getLogger(__name__)


def confirm_booking(session_id: UUID, data: BookingConfirm) -> ConfirmOut:
    sb = get_supabase()
    res = sb.table("sessions").select("*").eq("id", str(session_id)).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", "Session not found.")
    session = res.data[0]

    if session["status"] == "pending_payment":
        _verify_payment(session, data.order_id)
        sb.table("sessions").update({"status": "confirmed"}).eq("id", session["id"]).execute()
        # Paid: the coupon reserved at booking (if any) is now used for good.
        (sb.table("coupon_redemptions").update({"status": "used"})
         .eq("session_id", session["id"]).eq("status", "reserved").execute())
        _mark_paid(data.order_id)
    elif session["status"] != "confirmed":
        raise AppError(409, "not_confirmable", f"A {session['status']} session cannot be confirmed.")

    return ConfirmOut(session_id=session["id"], status="confirmed",
                      start_at=_ts(session["start_at"]), end_at=_ts(session["end_at"]))


def _verify_payment(session: dict, order_id: str) -> None:
    pay = get_medisina().call(ops.VERIFY_PAYMENT, json={"orderId": order_id})
    # The order must belong to THIS session's appointment, or anyone could confirm with another order.
    if int(pay.get("appointmentId", -1)) != session.get("medisina_appointment_id"):
        raise AppError(403, "order_mismatch", "This payment order is for a different session.")
    if pay.get("paymentStatus") != "SUCCESS":
        raise AppError(402, "payment_not_successful",
                       f"Payment is {pay.get('paymentStatus')}, not SUCCESS.")
    # What was paid must be what this booking costs (our price, after our coupon). A free order
    # is only valid when OUR total is 0.
    final = Decimal(str(session["final_amount"]))
    paid = pay.get("amount")
    if (paid is not None and Decimal(str(paid)) != final) or (pay.get("free") and final != 0):
        log.error("Order %s paid %s (free=%s) but session %s costs %s; not confirmed",
                  order_id, paid, pay.get("free"), session["id"], final)
        raise AppError(409, "amount_mismatch",
                       "The amount paid does not match your booking total. Please contact support.")


def _mark_paid(order_id: str) -> None:
    """Flip our payments row to paid. Best effort: the session is already confirmed."""
    try:
        (get_supabase().table("payments").update({"status": "paid"})
         .eq("gateway_order_id", order_id).execute())
    except Exception:
        log.exception("Could not mark payment order %s as paid", order_id)


def _ts(v: str) -> datetime:
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
