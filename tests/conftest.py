"""Never spend a developer's real Groq quota during regression tests."""
import pytest


@pytest.fixture(autouse=True)
def disable_live_groq(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
