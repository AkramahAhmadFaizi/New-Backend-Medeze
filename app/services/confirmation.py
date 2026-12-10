"""Confirm a paid booking: Meet link + every email, all owned by THIS backend.

    POST /bookings/{id}/confirm {order_id}
      1. ask Medisina to verify the Cashfree order (POST /payments/verify)   -> SUCCESS or stop
      2. sessions.status pending_payment -> confirmed                        -> new DB
      3. create a Google Calendar event with a Meet link for start..end      -> sessions.meeting_link
      4. send emails through Resend (booked + receipt now, reminders scheduled for 24h / 1h before)

Calling it again is safe and is how failures heal: the status step is skipped, the Meet link
is only created if missing, and every email has a unique key (see notifications.send_once),
so nothing goes out twice. A failed Meet/email never un-confirms a paid session.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings
from app.db import get_supabase
from app.errors import AppError
from app.integrations.meet_provider import MeetProviderError, get_meet_provider
from app.medisina import operations as ops
from app.medisina.client import MedisinaError, get_medisina
from app.schemas.notifications import BookingConfirm, ConfirmOut
from app.services import email_templates as tpl
from app.services.notifications import send_once

log = logging.getLogger(__name__)
DEFAULT_TZ = "Asia/Kolkata"                 # India-only for now (OTP allows +91 only)
RESEND_MAX_SCHEDULE_AHEAD = timedelta(days=29)   # Resend allows 30; keep a day of slack


def confirm_booking(session_id: UUID, data: BookingConfirm) -> ConfirmOut:
    sb = get_supabase()
    res = sb.table("sessions").select("*").eq("id", str(session_id)).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", "Session not found.")
    session = res.data[0]

    if session["status"] == "pending_payment":
        _verify_payment(session, data.order_id)
        sb.table("sessions").update({"status": "confirmed"}).eq("id", session["id"]).execute()
        session["status"] = "confirmed"
        # Paid: the coupon reserved at booking (if any) is now used for good.
        (sb.table("coupon_redemptions").update({"status": "used"})
         .eq("session_id", session["id"]).eq("status", "reserved").execute())
    elif session["status"] != "confirmed":
        raise AppError(409, "not_confirmable", f"A {session['status']} session cannot be confirmed.")

    start, end = _ts(session["start_at"]), _ts(session["end_at"])
    therapist = _one("therapists", "id,full_name,email", session["therapist_id"])
    client = _one("clients", "id,first_name,last_name,email", session["client_id"])

    link = session.get("meeting_link") or _create_meet(session, therapist, start, end)
    emails = _send_emails(session, therapist, client, start, end, link)
    return ConfirmOut(session_id=session["id"], status="confirmed", start_at=start, end_at=end,
                      meeting_link=link, emails=emails)


# ------------------------------------------------------------------ steps
def _verify_payment(session: dict, order_id: str) -> None:
    pay = get_medisina().call(ops.VERIFY_PAYMENT, json={"orderId": order_id})
    # The order must belong to THIS session's appointment, or anyone could confirm with another order.
    if int(pay.get("appointmentId", -1)) != session.get("medisina_appointment_id"):
        raise AppError(403, "order_mismatch", "This payment order is for a different session.")
    if pay.get("paymentStatus") != "SUCCESS":
        raise AppError(402, "payment_not_successful",
                       f"Payment is {pay.get('paymentStatus')}, not SUCCESS.")


def _create_meet(session: dict, therapist: dict, start: datetime, end: datetime) -> Optional[str]:
    try:
        ev = get_meet_provider().create(
            title=f"Medeze session with {therapist['full_name']}", start=start, end=end,
            request_id=f"session-{session['id']}")
    except MeetProviderError:
        log.exception("Meet link failed for session %s; confirm again to retry", session["id"])
        return None
    get_supabase().table("sessions").update(
        {"meeting_link": ev.meet_url, "google_event_id": ev.event_id}).eq("id", session["id"]).execute()
    return ev.meet_url


def _send_emails(session, therapist, client, start, end, link) -> dict[str, str]:
    s = get_settings()
    client_name = " ".join(p for p in (client.get("first_name"), client.get("last_name")) if p) or "there"
    tz_name = _timezone(session.get("medisina_appointment_id"))
    when = start.astimezone(ZoneInfo(tz_name)).strftime("%a, %d %b %Y, %I:%M %p")
    common = dict(startTimeFormatted=when, timezone=tz_name, appointmentType="Video (Google Meet)",
                  appUrl=f"{s.app_url.rstrip('/')}/appointments", meetUrl=link)
    people = [("client", client.get("email"), client_name, therapist["full_name"]),
              ("therapist", therapist.get("email"), therapist["full_name"], client_name)]
    now = datetime.now(timezone.utc)
    out: dict[str, str] = {}

    for audience, to, recipient, other in people:
        if not to:
            log.warning("No email on file for %s of session %s; skipped", audience, session["id"])
            continue
        v = dict(recipientName=recipient, counterpartyName=other, **common)

        def go(kind, at=None, attach=None, **extra):
            subject, html = tpl.render(kind, **v, **extra)
            out[f"{kind}:{audience}"] = send_once(
                session_id=session["id"], kind=kind, audience=audience, to=to,
                subject=subject, html=html, scheduled_at=at, attachments=attach)

        ics = tpl.ics(str(session["id"]), f"Medeze session with {therapist['full_name']}", start, end, link)
        go(tpl.BOOKED, attach=[("session.ics", ics)])
        if audience == "client":
            go(tpl.RECEIPT, amount=f"₹{session['final_amount']}")
        for kind, lead in ((tpl.REMINDER_24H, timedelta(hours=24)), (tpl.REMINDER_1H, timedelta(hours=1))):
            at = start - lead
            if now < at <= now + RESEND_MAX_SCHEDULE_AHEAD:
                go(kind, at=at)
            elif at > now:
                # Too far ahead for Resend's scheduler. TODO: a daily job that sends these.
                log.warning("Reminder %s for session %s is >29 days out; not scheduled", kind, session["id"])
    return out


# ------------------------------------------------------------------ helpers
def _timezone(appointment_id: Optional[int]) -> str:
    """Patient's timezone from Medisina's appointment; India if unknown."""
    if appointment_id:
        try:
            tz = get_medisina().call(ops.GET_APPOINTMENT, path_params={"id": appointment_id}).get("patientTimezone")
            if tz:
                ZoneInfo(tz)
                return tz
        except (MedisinaError, ZoneInfoNotFoundError, ValueError):
            pass
    return DEFAULT_TZ


def _one(table: str, cols: str, row_id: str) -> dict:
    res = get_supabase().table(table).select(cols).eq("id", row_id).limit(1).execute()
    if not res.data:
        raise AppError(404, "not_found", f"{table[:-1].capitalize()} not found.")
    return res.data[0]


def _ts(v: str) -> datetime:
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
