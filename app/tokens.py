"""Login sessions after a phone OTP.

After a correct OTP the user is "logged in" for OTP_TOKEN_TTL_SECONDS (30 min): a row
in public.auth_sessions, and a random session key in the browser. Every protected call
sends 'Authorization: Bearer <key>' and is checked against that row, so a session can
end early (logout) and a stolen database copy cannot log anyone in (only a keyed hash
of the key is stored).

Why not a cookie: the frontend (Netlify) and this API (Render) are different sites;
browsers increasingly block cookies between sites, so the key travels in a header.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from pydantic import BaseModel

from app.config import get_settings
from app.db import get_supabase
from app.errors import AppError

TABLE = "auth_sessions"
KEY_PREFIX = "mdz_"                       # makes a leaked key easy to recognise in logs
SEEN_EVERY = timedelta(seconds=60)        # update last_seen_at at most once a minute


class PhoneClaims(BaseModel):
    """Who is calling: the verified phone, and the client once it exists."""
    phone: str
    client_id: Optional[str]
    session_id: Optional[str] = None
    expires_at: Optional[datetime] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(v) -> Optional[datetime]:
    if v is None or isinstance(v, datetime):
        return v
    dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hash(key: str) -> str:
    secret = get_settings().otp_token_secret.get_secret_value().encode()
    return hmac.new(secret, key.encode(), hashlib.sha256).hexdigest()


def issue_phone_token(phone: str, client_id: Optional[str], ip: Optional[str] = None,
                      user_agent: Optional[str] = None) -> tuple[str, int]:
    """Start a session for a phone that just passed the OTP. Returns (key, seconds valid)."""
    ttl = get_settings().otp_token_ttl_seconds
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    now = _now()
    get_supabase().table(TABLE).insert({
        "token_hash": _hash(key),
        "phone": phone,
        "client_id": client_id,
        "created_at": now.isoformat(),
        "last_seen_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
        "ip": ip,
        "user_agent": (user_agent or "")[:300] or None,
    }).execute()
    return key, ttl


def _row(key: str) -> Optional[dict]:
    if not key.startswith(KEY_PREFIX):
        return None
    res = (get_supabase().table(TABLE).select("*")
           .eq("token_hash", _hash(key)).limit(1).execute())
    return res.data[0] if res.data else None


def decode_phone_token(key: str) -> PhoneClaims:
    """The live session for this key, or 401."""
    row = _row(key)
    if row is None:
        raise AppError(401, "invalid_token", "You are not logged in. Verify your phone first.")
    now = _now()
    if row.get("revoked_at"):
        raise AppError(401, "session_ended", "You logged out. Verify your phone again.")
    expires_at = _parse(row["expires_at"])
    if expires_at <= now:
        raise AppError(401, "session_expired", "Your session expired. Verify your phone again.")

    last_seen = _parse(row.get("last_seen_at"))
    if last_seen is None or now - last_seen >= SEEN_EVERY:
        get_supabase().table(TABLE).update({"last_seen_at": now.isoformat()}).eq(
            "id", row["id"]).execute()
    return PhoneClaims(phone=row["phone"], client_id=row.get("client_id"),
                       session_id=row["id"], expires_at=expires_at)


def attach_client(session_id: Optional[str], client_id: str) -> None:
    """A new client was just created in this session: remember who it is."""
    if session_id:
        get_supabase().table(TABLE).update({"client_id": str(client_id)}).eq(
            "id", session_id).execute()


def revoke(key: str) -> None:
    """Log out. Unknown or already-ended keys are ignored (logout always succeeds)."""
    row = _row(key)
    if row and not row.get("revoked_at"):
        get_supabase().table(TABLE).update({"revoked_at": _now().isoformat()}).eq(
            "id", row["id"]).execute()
