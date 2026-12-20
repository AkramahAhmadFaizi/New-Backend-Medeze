"""Email providers (adapter pattern), same idea as otp_provider.py.

Services call EmailProvider.send / .cancel and never talk to Resend directly.
Providers: fake (local/tests: prints to the terminal) and resend (real).
Switching = change EMAIL_PROVIDER in .env.
"""
import base64
import hashlib
import hmac
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Optional, Protocol

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)
RESEND_URL = "https://api.resend.com"
SVIX_TOLERANCE_SECONDS = 300


class EmailProviderError(Exception):
    """Provider unreachable or refused the message."""


@dataclass
class Email:
    to: str
    subject: str
    html: str
    idempotency_key: str
    scheduled_at: Optional[datetime] = None          # send later (Resend: up to 30 days ahead)
    attachments: list[tuple[str, bytes]] = field(default_factory=list)  # (filename, content)


class EmailProvider(Protocol):
    name: str

    def send(self, email: Email) -> str:
        """Send (or schedule) one email. Returns the provider's message id."""

    def cancel(self, message_id: str) -> None:
        """Cancel a scheduled email."""


class FakeEmailProvider:
    name = "fake"

    def __init__(self):
        self.sent: list[Email] = []   # tests read this

    def send(self, email: Email) -> str:
        self.sent.append(email)
        when = f" (scheduled {email.scheduled_at.isoformat()})" if email.scheduled_at else ""
        print(f"\n===== FAKE EMAIL to {email.to}{when}: {email.subject} =====\n{email.html}\n", flush=True)
        return f"fake-{uuid.uuid4().hex}"

    def cancel(self, message_id: str) -> None:
        print(f"===== FAKE EMAIL cancelled: {message_id} =====", flush=True)


class ResendProvider:
    name = "resend"

    def __init__(self, api_key: str, sender: str):
        self._sender = sender
        self._http = httpx.Client(
            base_url=RESEND_URL, timeout=15.0,
            headers={"Authorization": f"Bearer {api_key}"})

    def send(self, email: Email) -> str:
        payload: dict = {"from": self._sender, "to": [email.to],
                         "subject": email.subject, "html": email.html}
        if email.scheduled_at:
            payload["scheduled_at"] = email.scheduled_at.isoformat()
        if email.attachments:  # Resend does not accept attachments on scheduled emails
            payload["attachments"] = [
                {"filename": n, "content": base64.b64encode(c).decode()} for n, c in email.attachments]
        try:
            r = self._http.post("/emails", json=payload,
                                headers={"Idempotency-Key": email.idempotency_key})
        except httpx.HTTPError as e:
            raise EmailProviderError(f"Resend unreachable: {e}") from e
        if r.status_code >= 300:
            raise EmailProviderError(f"Resend {r.status_code}: {r.text[:300]}")
        return r.json()["id"]

    def cancel(self, message_id: str) -> None:
        try:
            r = self._http.post(f"/emails/{message_id}/cancel")
        except httpx.HTTPError as e:
            raise EmailProviderError(f"Resend unreachable: {e}") from e
        if r.status_code >= 300:
            raise EmailProviderError(f"Resend {r.status_code}: {r.text[:300]}")


def verify_webhook(secret: str, msg_id: str, timestamp: str, signature_header: str, body: bytes) -> bool:
    """Resend signs webhooks with Svix: HMAC-SHA256 over "<id>.<timestamp>.<body>"."""
    try:
        if abs(time.time() - int(timestamp)) > SVIX_TOLERANCE_SECONDS:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except (ValueError, TypeError):
        return False
    signed = f"{msg_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    # header looks like "v1,<sig> v1,<sig2>" (several while a secret is being rotated)
    return any(hmac.compare_digest(expected, part.split(",", 1)[1])
               for part in signature_header.split() if part.startswith("v1,"))


@lru_cache
def get_email_provider() -> EmailProvider:
    s = get_settings()
    if s.email_provider == "resend":
        return ResendProvider(s.resend_api_key.get_secret_value(), s.email_from)
    return FakeEmailProvider()
