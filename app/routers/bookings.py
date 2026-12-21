"""HTTP layer for bookings. No DB or Medisina code here.

Every route needs the OTP login (Authorization: Bearer <access_token>) and only works on the
caller's own booking (the client's phone must be the phone that logged in)."""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, status

from app.deps import require_phone_token
from app.schemas.bookings import BookingCreate, BookingOut
from app.schemas.payments import BookingConfirm, ConfirmOut, PaymentOrderOut
from app.services import bookings as service
from app.services import clients, confirmation, payments, reconcile
from app.tokens import PhoneClaims

router = APIRouter(prefix="/bookings", tags=["bookings"])


@router.post("", response_model=BookingOut, status_code=status.HTTP_201_CREATED)
def create_booking(
    body: BookingCreate,
    claims: PhoneClaims = Depends(require_phone_token),
    idempotency_key: Optional[str] = Header(
        None, alias="Idempotency-Key", min_length=1, max_length=128,
        description="Optional. One per click; send the same value when retrying that click so "
                    "a double submit never books twice."),
):
    clients.get_owned_client(body.client_id, claims.phone)   # 403 unless this is YOUR client
    return service.create_booking(body, idempotency_key)


@router.get("/{session_id}", response_model=BookingOut)
def get_booking(session_id: UUID, claims: PhoneClaims = Depends(require_phone_token)):
    service.assert_session_owner(session_id, claims.phone)
    return service.get_booking(session_id)


@router.post("/{session_id}/confirm", response_model=ConfirmOut)
def confirm_booking(session_id: UUID, body: BookingConfirm, background: BackgroundTasks,
                    claims: PhoneClaims = Depends(require_phone_token)):
    """After payment: verify it with Medisina, confirm the session and send the emails right away.
    Safe to call again. After answering, the same check the timer runs is done once in the
    background (volumes are small), so any other stuck booking is fixed immediately too."""
    service.assert_session_owner(session_id, claims.phone)
    out = confirmation.confirm_booking(session_id, body)
    background.add_task(reconcile.sweep_quietly)
    return out


@router.post("/{session_id}/payment-order", response_model=PaymentOrderOut)
def create_payment_order(session_id: UUID, claims: PhoneClaims = Depends(require_phone_token)):
    """Start the Cashfree payment for a held slot. The browser opens Cashfree's checkout with the
    returned payment_session_id, then calls /confirm with the order_id."""
    service.assert_session_owner(session_id, claims.phone)
    return payments.create_payment_order(session_id)
