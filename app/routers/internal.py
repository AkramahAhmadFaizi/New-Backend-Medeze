"""Endpoints for our own timer (cron-job.org), not for browsers. Hidden from /docs.

Protected by a shared secret in the header X-Cron-Secret. The sweep calls Medisina and writes to the
database, so an open URL would let anyone (bots included) hammer it. With CRON_SECRET unset the
route answers 404, i.e. it is switched off."""
import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Header

from app.config import get_settings
from app.errors import AppError
from app.schemas.internal import ReconcileOut
from app.services import reconcile

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


def require_cron_secret(x_cron_secret: Optional[str] = Header(None)) -> None:
    secret = get_settings().cron_secret
    expected = secret.get_secret_value() if secret else ""
    if not expected:
        raise AppError(404, "not_found", "Not found.")
    if not x_cron_secret or not hmac.compare_digest(x_cron_secret.encode(), expected.encode()):
        raise AppError(401, "invalid_secret", "Invalid or missing X-Cron-Secret.")


@router.post("/reconcile", response_model=ReconcileOut)
def reconcile_now(_: None = Depends(require_cron_secret)):
    """Confirm paid bookings the browser never confirmed, and free the slots of unpaid ones."""
    return reconcile.reconcile_pending()
