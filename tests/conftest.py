"""Shared test setup."""

import os

import pytest

# Tests never depend on the developer's .env: pin a provider before pos's
# config is imported (load_dotenv doesn't override what's already set).
# Nothing listens on this port, so no test reaches a real model.
for _key in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_KEY", "LMSTUDIO_API_KEY", "TAVILY_API_KEY"):
    os.environ[_key] = ""
os.environ["LMSTUDIO_BASE_URL"] = "http://127.0.0.1:9/v1"
os.environ["POS_MODEL"] = "lmstudio:test-model"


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


@pytest.fixture(autouse=True)
def _api_token(_throwaway_database, monkeypatch: pytest.MonkeyPatch):
    """Every TestClient is the user's own browser: it carries the API token.

    Tests of the token itself clear the cookie to play a stranger. The
    "first page load" claim starts fresh in every test.
    """
    from starlette.testclient import TestClient

    from pos import http_headers

    monkeypatch.setattr(http_headers, "_state", {"claimed": False})
    original = TestClient.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.cookies.set(http_headers.COOKIE, http_headers.api_token())

    monkeypatch.setattr(TestClient, "__init__", init)


@pytest.fixture(autouse=True)
def _no_personal_skills(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """The user's own ~/.config/pos/skills never leaks into a test."""
    from pos import agent

    monkeypatch.setattr(agent, "USER_SKILLS_DIR", tmp_path_factory.mktemp("no-personal-skills") / "skills")
