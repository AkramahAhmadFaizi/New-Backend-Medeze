"""Shape of Resend's webhook (delivery results)."""
from typing import Optional

from pydantic import BaseModel, ConfigDict


class ResendWebhookData(BaseModel):
    model_config = ConfigDict(extra="allow")   # Resend adds fields; we only need these
    email_id: Optional[str] = None
    to: list[str] | str = []
    bounce: Optional[dict] = None


class ResendWebhook(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    data: ResendWebhookData
