"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _testclient_host(monkeypatch: pytest.MonkeyPatch):
    """TestClient's default Host is "testserver"; let it through the host guard."""
    from pos import config

    monkeypatch.setattr(config, "ALLOWED_HOSTS", (*config.ALLOWED_HOSTS, "testserver"), raising=False)
