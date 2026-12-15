"""App entry point. Run with:  uvicorn app.main:app --reload"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.errors import register_error_handlers
from app.medisina.client import close_medisina
from app.routers import auth, bookings, clients, coupons, doctors, health, specialties, otp, webhooks

settings = get_settings()  # fail fast at startup if .env is missing or wrong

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
