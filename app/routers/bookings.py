"""HTTP layer for bookings. No DB or Medisina code here."""
from uuid import UUID

from fastapi import APIRouter, status

from app.schemas.bookings import BookingCreate, BookingOut
from app.schemas.notifications import BookingConfirm, ConfirmOut, PaymentOrderOut
from app.services import bookings as service
from app.services import confirmation, payments

router = APIRouter(prefix="/bookings", tags=["bookings"])


@router.post("", response_model=BookingOut, status_code=status.HTTP_201_CREATED)
def create_booking(body: BookingCreate):
    return service.create_booking(body)


@router.get("/{session_id}", response_model=BookingOut)
def get_booking(session_id: UUID):
    return service.get_booking(session_id)


@router.post("/{session_id}/confirm", response_model=ConfirmOut)
def confirm_booking(session_id: UUID, body: BookingConfirm):
    """After payment: verify it, confirm the session, create the Meet link, send the emails.
    Safe to call again; that is also how a failed Meet link / email is retried."""
    return confirmation.confirm_booking(session_id, body)


@router.post("/{session_id}/payment-order", response_model=PaymentOrderOut)
def create_payment_order(session_id: UUID):
    """Start the Cashfree payment for a held slot. The browser opens Cashfree's checkout with the
    returned payment_session_id, then calls /confirm with the order_id."""
    return payments.create_payment_order(session_id)
