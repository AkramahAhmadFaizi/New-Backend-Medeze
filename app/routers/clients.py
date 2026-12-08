"""HTTP layer for clients: URLs, status codes, request/response models. No DB code here."""
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.deps import require_phone_token
from app.schemas.clients import ClientCreate, ClientOut, ClientUpdate
from app.services import clients as service
from app.tokens import PhoneClaims, attach_client

router = APIRouter(prefix="/clients", tags=["clients"])


@router.post("", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
def create_client(body: ClientCreate, claims: PhoneClaims = Depends(require_phone_token)):
    """Requires 'Authorization: Bearer <access_token>' from POST /auth/otp/verify."""
    client = service.create_client(body, verified_phone=claims.phone)
    attach_client(claims.session_id, client.id)  # the session now knows who is logged in
    return client


@router.get("/{client_id}", response_model=ClientOut)
def get_client(client_id: UUID, claims: PhoneClaims = Depends(require_phone_token)):
    """Only the logged-in owner (the session's phone must be this client's phone)."""
    return service.get_owned_client(client_id, claims.phone)


@router.patch("/{client_id}", response_model=ClientOut)
def update_client(client_id: UUID, body: ClientUpdate,
                  claims: PhoneClaims = Depends(require_phone_token)):
    """Only the logged-in owner, same rule as GET."""
    service.get_owned_client(client_id, claims.phone)
    return service.update_client(client_id, body)