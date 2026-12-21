"""App entry point. Run with:  uvicorn app.main:app --reload"""
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.errors import register_error_handlers
from app.medisina.client import close_medisina
from app.routers import auth, bookings, clients, coupons, doctors, health, internal, specialties, otp, webhooks

log = logging.getLogger("uvicorn.error")   # the logger Render shows


def warn_if_partner_key_missing(s) -> None:
    """A missing partner key is allowed (the app still works) but silently breaks coupon and free
    bookings, so shout about it in the production logs. Never blocks startup."""
    if s.app_env == "production" and not s.medisina_partner_key:
        log.warning("PROD_PARTNER_API_KEY is not set: bookings that use a coupon, and free (0 rupee) "
                    "bookings, will fail at payment with amount_mismatch until it is added.")


def warn_if_emails_are_off(s) -> None:
    """EMAIL_PROVIDER=off is allowed (the app works) but nobody gets booking emails, so say so."""
    if s.app_env == "production" and s.email_provider == "off":
        log.warning("EMAIL_PROVIDER is off: no booking emails are sent. Set EMAIL_PROVIDER=resend "
                    "and RESEND_API_KEY to turn them on.")


def warn_if_cron_secret_missing(s) -> None:
    """Without CRON_SECRET the timer route is off, so a paid booking whose browser closed before
    /confirm is never fixed by the safety net."""
    if s.app_env == "production" and not (s.cron_secret and s.cron_secret.get_secret_value()):
        log.warning("CRON_SECRET is not set: POST /internal/reconcile is off, so paid bookings whose "
                    "browser closed early are not recovered by the timer.")


settings = get_settings()  # fail fast at startup if .env is missing or wrong
warn_if_partner_key_missing(settings)
warn_if_emails_are_off(settings)
warn_if_cron_secret_missing(settings)

# No public API docs in production.
_docs = {} if settings.app_env != "production" else dict(docs_url=None, redoc_url=None, openapi_url=None)
app = FastAPI(title="Therapy Platform API", version="0.4.0", **_docs)
# Token-based API (no cookies), so credentials stay off.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_origin_regex=settings.cor_origin_regex if False else settings.cors_origin_regex,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_error_handlers(app)
app.include_router(health.router)
app.include_router(clients.router)
app.include_router(doctors.router)
app.include_router(specialties.router)
app.include_router(bookings.router)
app.include_router(coupons.router)
app.include_router(otp.router)
app.include_router(auth.router)
app.include_router(webhooks.router)
app.include_router(internal.router)
