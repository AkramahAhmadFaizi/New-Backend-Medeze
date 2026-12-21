"""Production without a partner key must warn (but still start); everything else stays quiet."""
import logging
from types import SimpleNamespace

from app.main import warn_if_partner_key_missing


def run(caplog, app_env, key):
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        warn_if_partner_key_missing(SimpleNamespace(app_env=app_env, medisina_partner_key=key))
    return [r for r in caplog.records if "PROD_PARTNER_API_KEY" in r.getMessage()]


def test_production_without_key_warns(caplog):
    (rec,) = run(caplog, "production", None)
    assert rec.levelno == logging.WARNING and "amount_mismatch" in rec.getMessage()


def test_production_with_key_is_quiet(caplog):
    assert run(caplog, "production", "pk") == []


def test_local_and_staging_without_key_are_quiet(caplog):
    assert run(caplog, "local", None) == [] and run(caplog, "staging", None) == []
