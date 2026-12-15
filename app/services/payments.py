"""Start a Cashfree payment for a booking that is holding a slot (status pending_payment).

Medisina owns the Cashfree account and creates the order for the appointment; this backend
passes the order on to the browser and later checks it in confirmation.confirm_booking.
"""
import logging
from decimal import Decimal
from uuid import UUID

from app.db import get_supabase
from app.errors import AppError
from app.medisina import operations as ops
from app.medisina.client import MedisinaError, get_medisina
from app.schemas.notifications import PaymentOrderOut

log = logging.getLogger(__name__)

# Medisina's order error codes -> (our HTTP status, what to tell the person)
_ORDER_ERRORS = {
    "ALREADY_PAID": (409, "already_paid", "This session is already paid for."),
    "NOT_FOUND": (404, "appointment_not_found", "This booking is no longer held. Please pick a slot again."),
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

    try:
        order = get_medisina().call(ops.CREATE_PAYMENT_ORDER, json={"appointmentId": appointment_id})
    except MedisinaError as e:
        if e.code in _ORDER_ERRORS:
            status, code, message = _ORDER_ERRORS[e.code]
            raise AppError(status, code, message) from e
        raise

    amount = Decimal(str(order["amount"]))
    # Medisina prices the order from the doctor's fee and knows nothing of our coupon. Never charge
    # a different amount than the person was shown.
    if amount != Decimal(str(session["final_amount"])):
        log.error("Order %s amount %s != session %s final_amount %s; not offered for payment",
                  order.get("orderId"), amount, session["id"], session["final_amount"])
        raise AppError(409, "amount_mismatch",
                       "The amount to pay does not match your booking total. Please contact support.")

    return PaymentOrderOut(order_id=order["orderId"], payment_session_id=order["paymentSessionId"],
                           amount=amount, currency=order.get("currency") or "INR",
                           mock_mode=bool(order.get("mockMode")))
