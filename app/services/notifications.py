"""Send one email at most once, and keep a log row for it.

Flow (same idea as the old backend's email_logs + worker, without SNS/SQS):
  1. insert an email_log row with a unique idempotency_key  -> a repeat call finds it and stops
  2. skip addresses on the suppression list                 -> status "suppressed"
  3. hand the email to the provider                         -> status "sent" / "scheduled"
  4. provider failure                                       -> status "failed" (+ error)
A "failed" row is retried the next time the same key is requested (confirm is re-runnable).
Resend later reports delivered / bounced / complained through the webhook (apply_webhook_event).
"""
import logging
from datetime import datetime
from typing import Optional
from uuid import UUID

from app.db import get_supabase
from app.integrations.email_provider import Email, EmailProviderError, get_email_provider

log = logging.getLogger(__name__)
LOG, SUPPRESSED = "email_log", "email_suppressions"


def send_once(*, session_id: UUID | str, kind: str, audience: str, to: str, subject: str, html: str,
              scheduled_at: Optional[datetime] = None,
              attachments: Optional[list[tuple[str, bytes]]] = None) -> str:
    """Returns the final status. Never raises: a broken email must not undo a paid booking."""
    sb = get_supabase()
    key = f"session:{session_id}:{kind}:{audience}"
    to = to.strip().lower()

    existing = sb.table(LOG).select("id,status").eq("idempotency_key", key).limit(1).execute().data
    if existing and existing[0]["status"] != "failed":
        return existing[0]["status"]
    if existing:
        row_id = existing[0]["id"]
    else:
        row_id = sb.table(LOG).insert({
            "session_id": str(session_id), "kind": kind, "audience": audience, "recipient": to,
            "idempotency_key": key, "status": "queued",
            "scheduled_for": scheduled_at.isoformat() if scheduled_at else None,
        }).execute().data[0]["id"]

    if sb.table(SUPPRESSED).select("email").eq("email", to).limit(1).execute().data:
        _set(row_id, status="suppressed")
        return "suppressed"

    try:
        message_id = get_email_provider().send(Email(
            to=to, subject=subject, html=html, idempotency_key=key,
            scheduled_at=scheduled_at, attachments=attachments or []))
    except EmailProviderError as e:
        log.error("Email %s to %s failed: %s", key, to, e)
        _set(row_id, status="failed", error=str(e)[:500])
        return "failed"
    status = "scheduled" if scheduled_at else "sent"
    _set(row_id, status=status, provider_message_id=message_id, error=None)
    return status


def send_direct(*, to: str, subject: str, html: str, idempotency_key: str) -> bool:
    """Send one email with no log row (used for the team's copies; email_log only knows clients
    and doctors). Resend itself drops a repeat of the same idempotency key for 24 hours.
    Never raises. Returns True if the provider accepted it."""
    try:
        get_email_provider().send(Email(to=to.strip().lower(), subject=subject, html=html,
                                        idempotency_key=idempotency_key))
        return True
    except EmailProviderError as e:
        log.error("Email %s to %s failed: %s", idempotency_key, to, e)
        return False


def cancel_scheduled(session_id: UUID | str) -> None:
    """Cancel reminders that have not gone out yet (call when a session is cancelled)."""
    sb = get_supabase()
    rows = sb.table(LOG).select("id,provider_message_id").eq("session_id", str(session_id)) \
        .eq("status", "scheduled").execute().data
    for r in rows:
        try:
            get_email_provider().cancel(r["provider_message_id"])
            _set(r["id"], status="failed", error="cancelled")
        except EmailProviderError:
            log.exception("Could not cancel scheduled email %s", r["provider_message_id"])


# Resend event -> email_log status
_EVENT_STATUS = {"email.delivered": "delivered", "email.bounced": "bounced",
                 "email.complained": "complained"}


def apply_webhook_event(event_type: str, message_id: Optional[str], recipients: list[str],
                        bounce_type: Optional[str] = None) -> None:
    status = _EVENT_STATUS.get(event_type)
    if not status or not message_id:
        return  # sent/opened/clicked: nothing to record
    sb = get_supabase()
    sb.table(LOG).update({"status": status}).eq("provider_message_id", message_id).execute()
    # Hard bounces and spam complaints: stop mailing that address.
    hard = status == "bounced" and (bounce_type or "").lower() in ("hard", "permanent")
    if status == "complained" or hard:
        for addr in recipients:
            addr = addr.strip().lower()
            if not sb.table(SUPPRESSED).select("email").eq("email", addr).limit(1).execute().data:
                sb.table(SUPPRESSED).insert({"email": addr, "reason": status}).execute()


def _set(row_id: str, **fields) -> None:
    get_supabase().table(LOG).update(fields).eq("id", row_id).execute()
