"""Start a Cashfree payment for a booking that is holding a slot (status pending_payment).

Medisina owns the Cashfree account and creates the order for the appointment; this backend
passes the order on to the browser and later checks it in confirmation.confirm_booking.

Coupons: with a partner key we tell Medisina the price to charge (sessions.final_amount, after
OUR coupon). Medisina checks it (0, or between 1 and the fee) and charges exactly that. A total
of 0 gives a "free" order: no Cashfree checkout, the appointment is already scheduled.
"""
import logging
from decimal import Decimal
from uuid import UUID

from app.config import get_settings
from app.db import get_supabase
from app.errors import AppError
from app.medisina import operations as ops
from app.medisina.client import MedisinaError, get_medisina
from app.schemas.payments import PaymentOrderOut

log = logging.getLogger(__name__)

_MISMATCH = "The amount to pay does not match your booking total. Please contact support."
_DOWN = "Payments are temporarily unavailable. Please try again shortly."

# Medisina's order error codes -> (our HTTP status, our code, what to tell the person)
_ORDER_ERRORS = {
    "ALREADY_PAID": (409, "already_paid", "This session is already paid for."),
    "NOT_FOUND": (404, "appointment_not_found", "This booking is no longer held. Please pick a slot again."),
    "INVALID_AMOUNT": (409, "amount_mismatch", _MISMATCH),
    "PRICING_UNAVAILABLE": (409, "pricing_unavailable",
                            "This session's price is not available right now. Please try again shortly."),
    # Our own setup is wrong (wrong key, or the login is not the partner account): not the
    # customer's fault. Logged loudly below; the customer sees a neutral message.
    "AMOUNT_OVERRIDE_FORBIDDEN": (502, "payment_unavailable", _DOWN),
    "PHONE_REQUIRED": (502, "payment_unavailable", _DOWN),
}


def create_payment_order(session_id: UUID) -> PaymentOrderOut:
    res = get_supabase().table("sessions").select("*").eq("id", str(session_id)).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", "Session not found.")
    session = res.data[0]
    if session["status"] != "pending_payment":
        raise AppError(409, "not_payable", f"A {session['status']} session cannot be paid.")
    appointment_id = session.get("medisina_appointment_id")
    if not appointment_id:
        raise AppError(409, "not_payable", "This session has no appointment to pay for.")

    final = Decimal(str(session["final_amount"]))
    body: dict = {"appointmentId": appointment_id}
    headers = None
    partner_key = get_settings().medisina_partner_key
    if partner_key:
        body["amount"] = float(final.quantize(Decimal("0.01")))
        headers = {"X-Partner-Key": partner_key}

    try:
        order = get_medisina().call(ops.CREATE_PAYMENT_ORDER, json=body, headers=headers)
    except MedisinaError as e:
        if e.code in _ORDER_ERRORS:
            status, code, message = _ORDER_ERRORS[e.code]
            log.error("Medisina refused the payment order for appointment %s (session %s): %s %s",
                      appointment_id, session["id"], e.code, e.message)
            raise AppError(status, code, message) from e
        raise

    amount = Decimal(str(order["amount"]))
    free = bool(order.get("free"))
    # Never charge a different amount than the person was shown. A free order is accepted only
    # when OUR total is 0: Medisina alone can never make a paid booking free.
    if amount != final or (free and final != 0):
        log.error("Order %s amount %s != session %s final_amount %s (free=%s); not offered for payment",
                  order.get("orderId"), amount, session["id"], final, free)
        raise AppError(409, "amount_mismatch", _MISMATCH)
    if not free and not order.get("paymentSessionId"):
        log.error("Order %s has no paymentSessionId and is not free", order.get("orderId"))
        raise AppError(502, "payment_unavailable", _DOWN)

    _record_order(session["id"], order, amount, free)
    return PaymentOrderOut(order_id=order["orderId"], payment_session_id=order.get("paymentSessionId"),
                           amount=amount, currency=order.get("currency") or "INR",
                           mock_mode=bool(order.get("mockMode")), free=free)


def _record_order(session_id: str, order: dict, amount: Decimal, free: bool) -> None:
    """Remember the order id for this session (payments table). Best effort: a failure here must
    not stop the customer from paying, so it is logged, not raised."""
    try:
        sb = get_supabase()
        seen = sb.table("payments").select("id").eq("gateway_order_id", order["orderId"]).limit(1).execute()
        if seen.data:
            return
        sb.table("payments").insert({
            "session_id": session_id, "gateway": "free" if free else "cashfree",
            "gateway_order_id": order["orderId"], "amount": str(amount),
            "currency": order.get("currency") or "INR", "status": "created",
        }).execute()
    except Exception:
        log.exception("Could not record payment order %s for session %s", order.get("orderId"), session_id)
