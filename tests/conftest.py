"""Test settings: never touch a real database or SMS provider."""
import os

os.environ.setdefault("SUPABASE_URL", "https://test.supabase.co")
os.environ.setdefault("SUPABASE_SECRET_KEY", "sb_secret_test")
os.environ.setdefault("MEDISINA_API_BASE_URL", "https://medisina.test")
os.environ.setdefault("MEDISINA_EMAIL", "svc@example.com")
os.environ.setdefault("MEDISINA_PASSWORD", "test")
os.environ.setdefault("MEDISINA_USER_TYPE", "PATIENT")
os.environ["OTP_TOKEN_SECRET"] = "test-secret-" + "x" * 40
os.environ["OTP_PROVIDER"] = "fake"
os.environ["APP_ENV"] = "local"
os.environ["CRON_SECRET"] = ""              # the timer secret is set per test
os.environ["EMAIL_ADMIN_COPY"] = ""         # the team copy is switched on per test
os.environ["EMAIL_PROVIDER"] = "fake"       # tests never send real email; a shell value must not leak in
os.environ["RESEND_API_KEY"] = ""
os.environ["RESEND_WEBHOOK_SECRET"] = ""
os.environ["TWOFACTOR_API_KEY"] = ""        # a key exported in the developer's shell must not leak into tests
os.environ["DEV_PARTNER_API_KEY"] = ""    # tests set a key themselves when they need one
os.environ["PROD_PARTNER_API_KEY"] = ""