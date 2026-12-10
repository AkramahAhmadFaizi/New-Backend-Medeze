"""Google Meet providers (adapter pattern).

A Meet link has no time of its own, so we create a Google Calendar event for the
session's start/end with a Meet conference attached; the link belongs to that event.
We do NOT add attendees (sendUpdates=none): our own Resend email carries the link,
so nobody gets a second invitation from Google.

Providers: fake (local/tests) and google (Calendar API, OAuth refresh token).
"""
import logging
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Optional, Protocol

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)
TOKEN_URL = "https://oauth2.googleapis.com/token"
CAL_URL = "https://www.googleapis.com/calendar/v3"


class MeetProviderError(Exception):
    """Google unreachable or refused the request."""


@dataclass
class MeetEvent:
    event_id: str
    meet_url: str


class MeetProvider(Protocol):
    name: str

    def create(self, title: str, start: datetime, end: datetime, request_id: str,
               description: Optional[str] = None) -> MeetEvent: ...

    def delete(self, event_id: str) -> None: ...


class FakeMeetProvider:
    name = "fake"

    def __init__(self):
        self.created: list[MeetEvent] = []   # tests read this

    def create(self, title, start, end, request_id, description=None) -> MeetEvent:
        code = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(10))
        ev = MeetEvent(f"fake-{uuid.uuid4().hex}", f"https://meet.google.com/{code[:3]}-{code[3:7]}-{code[7:]}")
        self.created.append(ev)
        return ev

    def delete(self, event_id: str) -> None:
        pass


class GoogleMeetProvider:
    name = "google"

    def __init__(self, client_id: str, client_secret: str, refresh_token: str, calendar_id: str):
        self._cid, self._secret, self._refresh, self._cal = client_id, client_secret, refresh_token, calendar_id
        self._http = httpx.Client(timeout=15.0)
        self._token: Optional[str] = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def _access_token(self) -> str:
        with self._lock:
            if self._token and time.monotonic() < self._expires - 30:
                return self._token
            try:
                r = self._http.post(TOKEN_URL, data={
                    "client_id": self._cid, "client_secret": self._secret,
                    "refresh_token": self._refresh, "grant_type": "refresh_token"})
            except httpx.HTTPError as e:
                raise MeetProviderError(f"Google OAuth unreachable: {e}") from e
            if r.status_code >= 300:
                raise MeetProviderError(f"Google OAuth {r.status_code}: {r.text[:200]}")
            data = r.json()
            self._token = data["access_token"]
            self._expires = time.monotonic() + int(data.get("expires_in", 3600))
            return self._token

    def create(self, title, start, end, request_id, description=None) -> MeetEvent:
        body = {
            "summary": title,
            "description": description or "",
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
            # requestId makes the create idempotent: a retry returns the same event/link.
            "conferenceData": {"createRequest": {
                "requestId": request_id,
                "conferenceSolutionKey": {"type": "hangoutsMeet"}}},
        }
        try:
            r = self._http.post(
                f"{CAL_URL}/calendars/{self._cal}/events",
                params={"conferenceDataVersion": 1, "sendUpdates": "none"},
                json=body, headers={"Authorization": f"Bearer {self._access_token()}"})
        except httpx.HTTPError as e:
            raise MeetProviderError(f"Google Calendar unreachable: {e}") from e
        if r.status_code >= 300:
            raise MeetProviderError(f"Google Calendar {r.status_code}: {r.text[:300]}")
        data = r.json()
        url = data.get("hangoutLink")
        if not url:  # conference creation can be 'pending'; treat as failure so the caller retries
            raise MeetProviderError("Google created the event but no Meet link yet")
        return MeetEvent(data["id"], url)

    def delete(self, event_id: str) -> None:
        try:
            r = self._http.delete(f"{CAL_URL}/calendars/{self._cal}/events/{event_id}",
                                  params={"sendUpdates": "none"},
                                  headers={"Authorization": f"Bearer {self._access_token()}"})
        except httpx.HTTPError as e:
            raise MeetProviderError(f"Google Calendar unreachable: {e}") from e
        if r.status_code >= 300 and r.status_code not in (404, 410):
            raise MeetProviderError(f"Google Calendar {r.status_code}: {r.text[:200]}")


@lru_cache
def get_meet_provider() -> MeetProvider:
    s = get_settings()
    if s.meet_provider == "google":
        return GoogleMeetProvider(s.google_client_id, s.google_client_secret.get_secret_value(),
                                  s.google_refresh_token.get_secret_value(), s.google_calendar_id)
    return FakeMeetProvider()
