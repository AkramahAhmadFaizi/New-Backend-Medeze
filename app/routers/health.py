"""Health checks: is the server up, and can it reach the database?"""
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from postgrest.exceptions import APIError

from app.config import get_settings
from app.db import get_supabase
from app.medisina.client import MedisinaError, get_medisina

router = APIRouter(prefix="/health", tags=["health"])


def _error(status_code: int, key: str, detail: dict) -> JSONResponse:
    """Error detail is shown only outside production (it can leak internals)."""
    body = {key: "error"}
    if get_settings().app_env != "production":
        body.update(detail)
    return JSONResponse(status_code=status_code, content=body)


@router.get("")
def health():
    """Server is running. Does not touch the database."""
    return {"status": "ok"}


@router.get("/db")
def health_db():
    """Runs a tiny read on the clients table to prove the connection works."""
    try:
        get_supabase().table("clients").select("id").limit(1).execute()
        return {"database": "ok"}
    except APIError as e:
        return _error(503, "database", {"code": e.code, "message": e.message})
    except Exception as e:  # network errors, bad URL, etc.
        return _error(503, "database", {"message": f"{type(e).__name__}: {e}"})


@router.get("/medisina")
def health_medisina():
    """Proves MEDISINA_API_BASE_URL works and the .env credentials can get a token."""
    try:
        get_medisina().ensure_logged_in()
        return {"medisina": "ok"}
    except MedisinaError as e:
        return _error(503, "medisina", {"upstream_status": e.upstream_status,
                                        "code": e.code, "message": e.message})
