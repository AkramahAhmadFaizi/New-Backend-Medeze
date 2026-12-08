"""Shapes for the login session (GET /auth/session)."""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel

from app.schemas.clients import ClientOut


class SessionOut(BaseModel):
    """Who is logged in on this browser, and until when."""
    logged_in: bool = True
    phone: str
    client_id: Optional[UUID]
    is_new_client: bool              # true -> show "Your details" (POST /clients) next
    expires_at: datetime
    expires_in: int                  # seconds left
    client: Optional[ClientOut]      # filled for returning clients: pre-fill Review
