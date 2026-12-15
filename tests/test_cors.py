"""The live website must be able to call the API from the browser (CORS)."""
import pytest
from fastapi.testclient import TestClient

from app.main import app

api = TestClient(app)


def preflight(origin):
    return api.options("/bookings", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,authorization"})


@pytest.mark.parametrize("origin", [
    "https://platform-medeze.netlify.app",                     # live site
    "https://deploy-preview-12--platform-medeze.netlify.app",  # Netlify PR preview
    "http://localhost:5173",                                   # local dev
])
def test_site_allowed(origin):
    assert preflight(origin).headers.get("access-control-allow-origin") == origin


@pytest.mark.parametrize("origin", [
    "https://platform-medeze.netlify.app.evil.com",
    "https://other.netlify.app",
])
def test_other_sites_blocked(origin):
    assert "access-control-allow-origin" not in preflight(origin).headers
