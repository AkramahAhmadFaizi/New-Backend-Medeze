"""Resend webhook: delivery results (delivered / bounced / complained)."""
import json

from fastapi import APIRouter, Request

from app.config import get_settings
from app.errors import AppError
from app.integrations.email_provider import verify_webhook
from app.schemas.notifications import ResendWebhook
from app.services import notifications

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/resend")
async def resend_webhook(request: Request):
    secret = get_settings().resend_webhook_secret
    if not secret:  # fake provider: nothing signs these calls, so don't accept any
        raise AppError(404, "not_found", "Webhook is not enabled.")
    body = await request.body()   # the signature covers the exact raw bytes
    h = request.headers
    if not verify_webhook(secret.get_secret_value(), h.get("svix-id", ""), h.get("svix-timestamp", ""),
                          h.get("svix-signature", ""), body):
        raise AppError(401, "invalid_signature", "Invalid webhook signature.")
    try:
        event = ResendWebhook.model_validate(json.loads(body))
    except ValueError:
        raise AppError(400, "invalid_body", "Malformed webhook body.")
    to = event.data.to if isinstance(event.data.to, list) else [event.data.to]
    notifications.apply_webhook_event(
        event.type, event.data.email_id, to, (event.data.bounce or {}).get("type"))
    return {"ok": True}
