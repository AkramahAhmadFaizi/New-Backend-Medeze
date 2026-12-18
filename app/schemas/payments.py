"""Shapes for starting a payment and confirming a paid booking."""
from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.validate import InputModel


class BookingConfirm(InputModel):
    order_id: str = Field(min_length=1, max_length=100)   # Cashfree orderId from the payment step


class PaymentOrderOut(BaseModel):
    """What the browser hands to Cashfree's checkout, then sends back as order_id to /confirm."""
    order_id: str
    payment_session_id: Optional[str]    # None when free: there is no Cashfree checkout
    amount: Decimal
    currency: str
    mock_mode: bool = False              # true: Medisina's payment is simulated (no real charge)
    free: bool = False                   # true: total is 0. Skip checkout, call /confirm with order_id


class ConfirmOut(BaseModel):
    session_id: UUID
    status: Literal["confirmed"]
    start_at: datetime
    end_at: datetime
