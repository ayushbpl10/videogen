import pytest


@pytest.fixture(autouse=True)
def _safety_off_by_default(monkeypatch):
    """The content review needs an LLM; tests that exercise it turn it on explicitly."""
    monkeypatch.setenv("SAFETY_REVIEW", "false")
    monkeypatch.setenv("DISCLAIMER", "false")
    monkeypatch.setenv("VIDEO_CHECK", "false")


@pytest.fixture(autouse=True)
def _no_network_image_providers(monkeypatch):
    """Pollinations needs no key, so it would be tried for real in any chain test; tests enable it explicitly."""
    monkeypatch.setenv("POLLINATIONS_ENABLED", "false")
