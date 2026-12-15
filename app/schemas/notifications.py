"""Shapes for confirming a booking and for Resend's webhook."""
from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.validate import InputModel


class BookingConfirm(InputModel):
    order_id: str = Field(min_length=1, max_length=100)   # Cashfree orderId from the payment step


class PaymentOrderOut(BaseModel):
    """What the browser hands to Cashfree's checkout, then sends back as order_id to /confirm."""
    order_id: str
    payment_session_id: str
    amount: Decimal
    currency: str
    mock_mode: bool                      # true: Medisina's payment is simulated (no real charge)


EmailStatus = Literal["queued", "sent", "scheduled", "delivered", "bounced",
                      "complained", "suppressed", "failed"]


class ConfirmOut(BaseModel):
    session_id: UUID
    status: Literal["confirmed"]
    start_at: datetime
    end_at: datetime
    meeting_link: Optional[str]          # null if Google was down; calling confirm again retries it
    emails: dict[str, EmailStatus]       # e.g. {"booked:client": "sent", "reminder_1h:client": "scheduled"}


class ResendWebhookData(BaseModel):
    model_config = ConfigDict(extra="allow")   # Resend adds fields; we only need these
    email_id: Optional[str] = None
    to: list[str] | str = []
    bounce: Optional[dict] = None


class ResendWebhook(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    data: ResendWebhookData
