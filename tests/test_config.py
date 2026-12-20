"""SUPABASE_URL rules: https everywhere, plain http only for local Supabase."""
import pytest
from pydantic import ValidationError

from app.config import Settings

BASE = dict(
    _env_file=None,
    supabase_secret_key="sb_secret_x",
    otp_token_secret="s" * 40,
    medisina_api_base_url="https://medisina.example.com",
    medisina_email="svc@example.com",
    medisina_password="x",
    medisina_user_type="PATIENT",
)


@pytest.mark.parametrize("url", ["https://abcd.supabase.co", "http://127.0.0.1:54321",
                                 "http://localhost:54321", "http://host.docker.internal:54321/"])
def test_allowed_urls(url):
    assert Settings(**BASE, supabase_url=url).supabase_url == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://abcd.supabase.co", "https://abcd.supabase.co/rest/v1",
                                 "http://localhost.evil.com", "http://127.0.0.1.evil.com:54321",
                                 "ftp://x", "abcd.supabase.co"])
def test_rejected_urls(url):
    with pytest.raises(ValidationError):
        Settings(**BASE, supabase_url=url)


def test_production_needs_https():
    with pytest.raises(ValidationError):
        Settings(**BASE, supabase_url="http://localhost:54321", app_env="production",
                 otp_provider="2factor", twofactor_api_key="k")


def test_cors_origin_list_parsing():
    s = Settings(**BASE, supabase_url="https://abcd.supabase.co",
                 cors_origins=" https://a.com/ , https://b.com ,")
    assert s.cors_origin_list == ["https://a.com", "https://b.com"]


def test_production_rejects_wildcard_cors():
    with pytest.raises(ValidationError):
        Settings(**BASE, supabase_url="https://abcd.supabase.co", app_env="production",
                 otp_provider="2factor", twofactor_api_key="k", cors_origins="*")


def test_cors_header_for_allowed_origin():
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).options("/health", headers={
        "Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_partner_key_is_picked_by_environment():
    k = dict(dev_partner_api_key="dev-key", prod_partner_api_key="prod-key")
    base = dict(supabase_url="https://abcd.supabase.co", **k)
    assert Settings(**BASE, **base).medisina_partner_key == "dev-key"                       # local -> DEV
    assert Settings(**BASE, **base, app_env="staging").medisina_partner_key == "dev-key"
    prod = Settings(**BASE, **base, app_env="production", otp_provider="2factor", twofactor_api_key="x",
                    email_provider="off")
    assert prod.medisina_partner_key == "prod-key"                                          # production -> PROD


def test_no_partner_key_means_old_behaviour():
    s = Settings(**BASE, supabase_url="https://abcd.supabase.co", dev_partner_api_key="  ")
    assert s.medisina_partner_key is None                    # blank counts as not set
    assert Settings(**BASE, supabase_url="https://abcd.supabase.co").medisina_partner_key is None


# ---- email provider rules ----
def test_email_is_off_by_default(monkeypatch):
    monkeypatch.delenv("EMAIL_PROVIDER", raising=False)
    assert Settings(**BASE, supabase_url="https://abcd.supabase.co").email_provider == "off"


PROD = dict(supabase_url="https://abcd.supabase.co", app_env="production",
            otp_provider="2factor", twofactor_api_key="k")


def test_production_allows_email_off_and_resend_but_not_fake():
    assert Settings(**BASE, **PROD, email_provider="off").email_provider == "off"
    assert Settings(**BASE, **PROD, email_provider="resend", resend_api_key="re_x").email_provider == "resend"
    with pytest.raises(ValidationError):
        Settings(**BASE, **PROD, email_provider="fake")


def test_resend_needs_only_the_api_key_not_the_webhook_secret():
    with pytest.raises(ValidationError):
        Settings(**BASE, supabase_url="https://abcd.supabase.co", email_provider="resend")
    ok = Settings(**BASE, supabase_url="https://abcd.supabase.co", email_provider="resend", resend_api_key="re_x")
    assert not ok.resend_webhook_secret          # empty/unset: the webhook is simply off


def test_admin_copy_list_is_cleaned_up():
    s = Settings(**BASE, supabase_url="https://abcd.supabase.co", email_admin_copy=" A@x.com ,b@x.com,, ")
    assert s.email_admin_copy_list == ["a@x.com", "b@x.com"]
    assert Settings(**BASE, supabase_url="https://abcd.supabase.co", email_admin_copy="").email_admin_copy_list == []
