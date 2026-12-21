"""Confirm a paid booking.

    POST /bookings/{id}/confirm {order_id}
      1. ask Medisina to verify the Cashfree order (POST /payments/verify)   -> SUCCESS or stop
      2. sessions.status pending_payment -> confirmed                        -> new DB
      3. the coupon reserved at booking (if any) becomes "used"
      4. emails (booked, receipt, 24h and 1h reminders) to the client and the doctor

Calling it again is safe: once the session is confirmed, nothing is verified or changed again,
and every email has a unique key (see notifications.send_once), so nothing goes out twice.
A failed email is retried by calling confirm again and NEVER un-confirms a paid session.
"""
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings
from app.db import get_supabase
from app.errors import AppError
from app.medisina import operations as ops
from app.medisina.client import MedisinaError, get_medisina
from app.schemas.payments import BookingConfirm, ConfirmOut
from app.services import email_templates as tpl
from app.services.notifications import send_direct, send_once

log = logging.getLogger(__name__)
DEFAULT_TZ = "Asia/Kolkata"                       # India-only for now (OTP allows +91 only)
RESEND_MAX_SCHEDULE_AHEAD = timedelta(days=29)    # Resend allows 30; keep a day of slack


def confirm_booking(session_id: UUID, data: BookingConfirm) -> ConfirmOut:
    sb = get_supabase()
    res = sb.table("sessions").select("*").eq("id", str(session_id)).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", "Session not found.")
    session = res.data[0]

    just_confirmed = False
    if session["status"] == "pending_payment":
        _verify_payment(session, data.order_id)
        just_confirmed = True
        sb.table("sessions").update({"status": "confirmed"}).eq("id", session["id"]).execute()
        # Paid: the coupon reserved at booking (if any) is now used for good.
        (sb.table("coupon_redemptions").update({"status": "used"})
         .eq("session_id", session["id"]).eq("status", "reserved").execute())
        _mark_paid(data.order_id)
    elif session["status"] != "confirmed":
        raise AppError(409, "not_confirmable", f"A {session['status']} session cannot be confirmed.")

    start, end = _ts(session["start_at"]), _ts(session["end_at"])
    try:
        _send_emails(session, start, end, notify_team=just_confirmed)
    except Exception:   # a broken email must never undo (or fail) a paid booking
        log.exception("Emails for session %s failed; call confirm again to retry", session["id"])
    return ConfirmOut(session_id=session["id"], status="confirmed", start_at=start, end_at=end)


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


# ------------------------------------------------------------------ emails
def _send_emails(session: dict, start: datetime, end: datetime, notify_team: bool = False) -> None:
    if get_settings().email_provider == "off":
        return
    therapist = _one("therapists", "id,full_name,email", session["therapist_id"])
    client = _one("clients", "id,first_name,last_name,email", session["client_id"])
    client_name = " ".join(p for p in (client.get("first_name"), client.get("last_name")) if p) or "there"
    patient_tz, doctor_tz = _timezones(session.get("medisina_appointment_id"))
    people = [("client", client.get("email"), client_name, therapist["full_name"], patient_tz),
              ("therapist", therapist.get("email"), therapist["full_name"], client_name, doctor_tz)]
    free = Decimal(str(session["final_amount"])) == 0
    now = datetime.now(timezone.utc)

    for audience, to, recipient, other, tz_name in people:
        if not to:
            log.warning("No email on file for the %s of session %s; skipped", audience, session["id"])
            continue
        v = dict(recipientName=recipient, counterpartyName=other, timezone=tz_name,
                 appointmentType="Video call",
                 startTimeFormatted=start.astimezone(ZoneInfo(tz_name)).strftime("%a, %d %b %Y, %I:%M %p"))

        def go(kind, at=None, attach=None, **extra):
            subject, html = tpl.render(kind, **v, **extra)
            send_once(session_id=session["id"], kind=kind, audience=audience, to=to,
                      subject=subject, html=html, scheduled_at=at, attachments=attach)

        ics = tpl.ics(str(session["id"]), f"Medeze session with {therapist['full_name']}", start, end)
        go(tpl.BOOKED, attach=[("session.ics", ics)])
        if audience == "client" and not free:     # nothing was paid on a free booking
            go(tpl.RECEIPT, amount=f"₹{session['final_amount']}")
        for kind, lead in ((tpl.REMINDER_24H, timedelta(hours=24)), (tpl.REMINDER_1H, timedelta(hours=1))):
            at = start - lead
            if now < at <= now + RESEND_MAX_SCHEDULE_AHEAD:
                go(kind, at=at)
            elif at > now:
                # Too far ahead for Resend's scheduler. A daily job would be needed (not built yet).
                log.warning("Reminder %s for session %s is >29 days out; not scheduled", kind, session["id"])

    if notify_team:   # only the call that confirmed the booking, so a repeat /confirm never re-sends
        _copy_to_team(session, therapist, client, client_name, start, free)


def _copy_to_team(session: dict, therapist: dict, client: dict, client_name: str,
                  start: datetime, free: bool) -> None:
    """The booked email (and the receipt) also go to EMAIL_ADMIN_COPY, in India time."""
    team = get_settings().email_admin_copy_list
    if not team:
        return
    try:
        v = dict(recipientName="Medeze team", timezone=DEFAULT_TZ, appointmentType="Video call",
                 counterpartyName=f"{therapist['full_name']} (client: {client_name}, {client.get('email') or 'no email'})",
                 startTimeFormatted=start.astimezone(ZoneInfo(DEFAULT_TZ)).strftime("%a, %d %b %Y, %I:%M %p"))
        kinds = [(tpl.BOOKED, {})] + ([] if free else [(tpl.RECEIPT, {"amount": f"₹{session['final_amount']}"})])
        for to in team:
            for kind, extra in kinds:
                subject, html = tpl.render(kind, **v, **extra)
                send_direct(to=to, subject=f"[Booking] {subject}", html=html,
                            idempotency_key=f"session:{session['id']}:team-{kind}:{to}")
    except Exception:   # a copy for the team must never affect anyone else
        log.exception("Team copy for session %s failed", session["id"])


def _timezones(appointment_id: Optional[int]) -> tuple[str, str]:
    """(patient's timezone, doctor's timezone) from Medisina's appointment; India if unknown."""
    patient = doctor = DEFAULT_TZ
    if appointment_id:
        try:
            appt = get_medisina().call(ops.GET_APPOINTMENT, path_params={"id": appointment_id})
            patient = _valid_tz(appt.get("patientTimezone")) or DEFAULT_TZ
            doctor = _valid_tz(appt.get("doctorTimezone")) or DEFAULT_TZ
        except MedisinaError:
            pass
    return patient, doctor


def _valid_tz(name: Optional[str]) -> Optional[str]:
    try:
        return name if name and ZoneInfo(name) else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _one(table: str, cols: str, row_id: str) -> dict:
    res = get_supabase().table(table).select(cols).eq("id", row_id).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", f"{table[:-1].capitalize()} not found.")
    return res.data[0]
