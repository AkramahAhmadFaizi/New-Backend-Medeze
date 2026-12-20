"""Every setting the app reads must be documented in .env.example (as a line or a commented line).
If this fails: add the new setting to .env.example (and to Render) in the same change."""
from pathlib import Path

from app.config import Settings

EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


def test_every_setting_is_in_env_example():
    text = EXAMPLE.read_text().upper()
    missing = [name.upper() for name in Settings.model_fields if name.upper() not in text]
    assert not missing, f"Add these to .env.example: {missing}"
