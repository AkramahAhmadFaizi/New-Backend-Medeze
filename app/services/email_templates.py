"""Email bodies. Plain HTML with {{var}} placeholders, like the old backend's templates.

Every value is HTML-escaped on the way in, so a client name or concern can't inject markup.
The old backend's APPOINTMENT_BOOKED / PAYMENT_RECEIPT / reminder emails are replaced by
the four kinds below; the Meet link is part of `booked` and both reminders.
"""
import re
from datetime import datetime, timezone
from html import escape

BOOKED = "booked"
RECEIPT = "receipt"
REMINDER_24H = "reminder_24h"
REMINDER_1H = "reminder_1h"

_LAYOUT = """<!doctype html><html><body style="font-family:Arial,sans-serif;color:#222;max-width:560px;margin:auto">
<div style="padding:16px 0;border-bottom:1px solid #eee"><strong>Medeze</strong></div>
{{body}}
<p style="color:#888;font-size:12px;margin-top:32px">You are receiving this because of a session booked on Medeze.</p>
</body></html>"""

_JOIN = ('<p><a href="{{meetUrl}}" style="display:inline-block;padding:12px 20px;background:#1a73e8;'
         'color:#fff;border-radius:6px;text-decoration:none">Join session (Google Meet)</a></p>'
         '<p style="font-size:13px;color:#555">Or open: {{meetUrl}}</p>')
_NO_LINK = "<p>Your joining link will be shared with you before the session.</p>"

_BODIES = {
    BOOKED: ("Medeze — Session booked",
             "<h2>Session booked</h2><p>Hello {{recipientName}},</p>"
             "<p>A session has been booked with <strong>{{counterpartyName}}</strong>.</p>"
             "<ul><li><strong>When:</strong> {{startTimeFormatted}} ({{timezone}})</li>"
             "<li><strong>Type:</strong> {{appointmentType}}</li></ul>"
             "<p>Payment received. Your session is confirmed.</p>{{join}}"
             '<p><a href="{{appUrl}}">View session</a></p>'),
    RECEIPT: ("Medeze — Payment receipt",
              "<h2>Payment received</h2><p>Hello {{recipientName}},</p>"
              "<p>We received <strong>{{amount}}</strong> for your session with "
              "<strong>{{counterpartyName}}</strong> on {{startTimeFormatted}} ({{timezone}}).</p>"),
    REMINDER_24H: ("Medeze — Your session is tomorrow",
                   "<h2>Session in 24 hours</h2><p>Hello {{recipientName}},</p>"
                   "<p>Your session with <strong>{{counterpartyName}}</strong> starts at "
                   "{{startTimeFormatted}} ({{timezone}}).</p>{{join}}"),
    REMINDER_1H: ("Medeze — Your session starts in 1 hour",
                  "<h2>Session in 1 hour</h2><p>Hello {{recipientName}},</p>"
                  "<p>Your session with <strong>{{counterpartyName}}</strong> starts at "
                  "{{startTimeFormatted}} ({{timezone}}).</p>{{join}}"),
}


def _fill(template: str, values: dict) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), "")), template)


def render(kind: str, **v) -> tuple[str, str]:
    """Returns (subject, html). Expected v: recipientName, counterpartyName, startTimeFormatted,
    timezone, appointmentType, appUrl, meetUrl (optional), amount (receipt only)."""
    subject, body = _BODIES[kind]
    safe = {k: escape(str(x)) for k, x in v.items() if x is not None}
    safe["join"] = _fill(_JOIN, safe) if v.get("meetUrl") else _NO_LINK
    return subject, _fill(_LAYOUT, {"body": _fill(body, safe)})


def ics(uid: str, title: str, start: datetime, end: datetime, meet_url: str | None) -> bytes:
    """A calendar file so the session lands in the client's calendar at the right time."""
    def f(d: datetime) -> str:
        return d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    now = datetime.now(timezone.utc)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Medeze//Sessions//EN", "METHOD:PUBLISH",
             "BEGIN:VEVENT", f"UID:{uid}@medeze", f"DTSTAMP:{f(now)}",
             f"DTSTART:{f(start)}", f"DTEND:{f(end)}", f"SUMMARY:{_ics_escape(title)}"]
    if meet_url:
        lines += [f"LOCATION:{meet_url}", f"URL:{meet_url}",
                  f"DESCRIPTION:{_ics_escape('Join: ' + meet_url)}"]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(lines) + "\r\n").encode()


def _ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
