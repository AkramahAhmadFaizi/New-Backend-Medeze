"""Login session: is this browser still logged in, and logging out.

The session itself is created by POST /auth/otp/verify (see app/tokens.py).
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Response, status
from fastapi.security import HTTPAuthorizationCredentials

from app.deps import _bearer, require_phone_token
from app.schemas.auth import SessionOut
from app.services import clients as clients_service
from app.tokens import PhoneClaims, revoke

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/session", response_model=SessionOut)
def get_session(claims: PhoneClaims = Depends(require_phone_token)):
    """200 while the login is live (the app skips the OTP); 401 once it expired or ended."""
    client = clients_service.get_client(claims.client_id) if claims.client_id else None
    left = int((claims.expires_at - datetime.now(timezone.utc)).total_seconds())
    return SessionOut(phone=claims.phone, client_id=claims.client_id,
                      is_new_client=claims.client_id is None,
                      expires_at=claims.expires_at, expires_in=max(left, 0), client=client)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)):
    """Ends this login now. Always 204, even if it had already ended."""
    if creds is not None:
        revoke(creds.credentials)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
