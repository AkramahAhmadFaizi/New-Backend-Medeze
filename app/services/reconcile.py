"""Safety net for bookings that were never confirmed.

Normal path: the customer pays, the browser calls POST /bookings/{id}/confirm, emails go out at once.
This sweep covers what that path misses:
  * paid, but the browser closed before calling /confirm  -> verify the order with Medisina, confirm
    (the same confirm_booking: coupon used, payment marked paid, emails sent)
  * never paid and Medisina already freed the slot         -> cancel our booking, give the coupon
    back, reopen the slot
It runs from the timer (POST /internal/reconcile) and in the background after every /confirm.
Paid always wins over expired. One bad booking never stops the others.
"""
import logging
import threading
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.db import get_supabase
from app.errors import AppError
from app.medisina import operations as ops
from app.medisina.client import get_medisina
from app.schemas.payments import BookingConfirm
from app.services import bookings, confirmation

log = logging.getLogger(__name__)

MIN_AGE = timedelta(minutes=2)    # leave people who are paying right now alone
BATCH = 50
_running = threading.Lock()       # one sweep at a time per process


def reconcile_pending(limit: int = BATCH, min_age: timedelta = MIN_AGE) -> dict:
    counts = dict(checked=0, confirmed=0, expired=0, still_pending=0, errors=0, busy=False)
    if not _running.acquire(blocking=False):
        counts["busy"] = True
        return counts
    try:
        cutoff = (datetime.now(timezone.utc) - min_age).isoformat()
        rows = (get_supabase().table("sessions").select("*").eq("status", "pending_payment")
                .lt("created_at", cutoff).order("created_at").limit(limit).execute().data)
        for session in rows:
            counts["checked"] += 1
            try:
                counts[_check(session)] += 1
            except Exception:
                log.exception("Reconcile: could not check session %s", session.get("id"))
                counts["errors"] += 1
        if counts["confirmed"] or counts["expired"] or counts["errors"]:
            log.info("Reconcile: %s", counts)
        return counts
    finally:
        _running.release()


def sweep_quietly() -> None:
    """For background use after a /confirm: never raises."""
    try:
        reconcile_pending()
    except Exception:
        log.exception("Background reconcile failed")


def _check(session: dict) -> str:
    """Returns 'confirmed', 'expired' or 'still_pending'."""
    order_ids = _order_ids(session["id"])
    for order_id in order_ids:
        try:
            confirmation.confirm_booking(UUID(str(session["id"])), BookingConfirm(order_id=order_id))
            return "confirmed"
        except AppError as e:
            if e.code != "payment_not_successful":   # 402 just means: not paid (yet)
                raise

    appointment_id = session.get("medisina_appointment_id")
    if not appointment_id:
        return "still_pending"
    status = str(get_medisina().call(ops.GET_APPOINTMENT, path_params={"id": appointment_id})
                 .get("status") or "").upper()
    if status == "CANCELLED":
        bookings.expire_session(session)
        return "expired"
    if not order_ids and status in ("SCHEDULED", "CONFIRMED", "IN_PROGRESS", "COMPLETED"):
        # Looks paid in Medisina but we never stored its order id, so we cannot verify it.
        log.warning("Session %s looks paid in Medisina (appointment %s) but has no stored order id: "
                    "check it by hand", session["id"], appointment_id)
    return "still_pending"


def _order_ids(session_id) -> list[str]:
    """Every payment order recorded for this session, newest first."""
    rows = (get_supabase().table("payments").select("gateway_order_id").eq("session_id", str(session_id))
            .order("created_at", desc=True).limit(5).execute().data)
    return [r["gateway_order_id"] for r in rows if r.get("gateway_order_id")]
