"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _testclient_host(monkeypatch: pytest.MonkeyPatch):
    """TestClient's default Host is "testserver"; let it through the host guard."""
    from pos import config

    monkeypatch.setattr(config, "ALLOWED_HOSTS", (*config.ALLOWED_HOSTS, "testserver"), raising=False)


@pytest.fixture(autouse=True)
def _throwaway_database(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Every test gets its own empty data folder, never the real one.

    Tests that call the chat route save sessions; without this they landed in
    data/checkpoint.db and showed up in the user's sidebar.
    """
    from pos import db

    data = tmp_path_factory.mktemp("pos-data")
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
