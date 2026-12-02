import pytest


@pytest.fixture(autouse=True)
def _safety_off_by_default(monkeypatch):
    """The content review needs an LLM; tests that exercise it turn it on explicitly."""
    monkeypatch.setenv("SAFETY_REVIEW", "false")
    monkeypatch.setenv("DISCLAIMER", "false")
