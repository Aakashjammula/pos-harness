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
# Nor on the developer's Claude Code / pos settings files (settings_files.py):
# an empty folder stands in for ~/.claude and ~/.config/pos.
import tempfile as _tempfile

_SETTINGS_HOME = _tempfile.mkdtemp(prefix="pos-test-settings-")
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(_SETTINGS_HOME, "claude")
os.environ["POS_SETTINGS_FILE"] = os.path.join(_SETTINGS_HOME, "pos-settings.json")
# The shell sandbox is off by default (as in Claude Code); most tests
# exercise it, so the suite runs with it on. Tests of the default pass their
# own environment (config.sandbox_level) or patch config.SANDBOX_FROM_ENV.
os.environ["POS_SANDBOX"] = "on"
for _key in ("POS_SHELL_NETWORK", "POS_REQUIRE_SANDBOX", "POS_SANDBOX_DOMAINS", "POS_SANDBOX_PORTS", "POS_SANDBOX_WRITE"):
    os.environ.pop(_key, None)


@pytest.fixture(autouse=True)
def _symlinks_or_skip(monkeypatch: pytest.MonkeyPatch):
    """On Windows, making a symlink needs Developer Mode or admin rights
    (GitHub's runners have them; most desktops don't). A test that needs one
    is skipped there, not failed."""
    import sys
    from pathlib import Path

    if sys.platform != "win32":
        return

    def from_pytest() -> bool:
        # pytest's own tmp_path makes a `-current` symlink and copes when it can't.
        # The first caller that isn't pathlib or this shim decides.
        frame = sys._getframe(2)
        while frame is not None:
            name = frame.f_globals.get("__name__", "")
            if not (name.startswith("pathlib") or name == __name__):
                return name.startswith("_pytest.")
            frame = frame.f_back
        return False

    def guarded(make):
        def wrapper(*args, **kwargs):
            try:
                return make(*args, **kwargs)
            except OSError as e:
                if getattr(e, "winerror", None) == 1314 and not from_pytest():  # ERROR_PRIVILEGE_NOT_HELD
                    pytest.skip("creating symlinks needs Developer Mode on Windows")
                raise
        return wrapper

    monkeypatch.setattr(os, "symlink", guarded(os.symlink))
    monkeypatch.setattr(Path, "symlink_to", guarded(Path.symlink_to))


@pytest.fixture(autouse=True)
def _refuse_lmstudio_at_once(monkeypatch: pytest.MonkeyPatch):
    """Nothing listens where the tests point LM Studio. Linux refuses such a
    connection at once; Windows takes ~2 s (4 s via `localhost`), on every
    model lookup -- which made the suite take many minutes there. Tests that
    fake LM Studio patch urlopen themselves, after this."""
    import sys
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit

    if sys.platform != "win32":
        return
    real = urllib.request.urlopen

    def urlopen(request, *args, **kwargs):
        parts = urlsplit(str(getattr(request, "full_url", request)))
        # The closed ports tests point LM Studio at.
        if parts.hostname in ("127.0.0.1", "localhost") and parts.port in (1, 9, 1234):
            raise urllib.error.URLError(ConnectionRefusedError(10061, "No connection could be made"))
        return real(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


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
def _no_price_downloads(_throwaway_database, monkeypatch: pytest.MonkeyPatch):
    """Prices come from the copy shipped with pos: no test downloads the
    catalogue or reads the developer's cached one. Tests of downloading
    unset POS_MODELS_OFFLINE themselves."""
    from pos import db, models, pricing

    monkeypatch.setenv("POS_MODELS_OFFLINE", "1")
    for name in ("POS_MODELS_URL", "POS_MODELS_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(models, "CACHE_PATH", db.DB_DIR / "models.json")
    monkeypatch.setattr(models, "_cache_memo", None)
    monkeypatch.setattr(models, "_retry_after", 0.0)
    monkeypatch.setattr(models, "_warned", None)
    monkeypatch.setattr(models, "_source", {"source": "none", "updated": None, "reason": None})
    pricing._catalogue_plan.cache_clear()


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
def _no_personal_hf_login(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """The user's own Hugging Face logins (pos's and the CLI's) never leak into a test."""
    from pos import hf_auth

    d = tmp_path_factory.mktemp("no-hf-login")
    monkeypatch.setattr(hf_auth, "TOKEN_PATH", d / "hf-token")
    monkeypatch.setattr(hf_auth, "LOGIN_PATH", d / "hf-login.json")
    monkeypatch.setattr(hf_auth, "EXTERNAL_OFF_PATH", d / "hf-ignore-external")
    monkeypatch.setattr(hf_auth, "_hub_get_token", lambda: None)
    monkeypatch.setattr(hf_auth, "_refresh_retry_at", 0.0)
    # No test probes the real network for a dead IPv6 route.
    from pos import netfamily

    monkeypatch.setattr(netfamily, "ipv6_ok", lambda host, port=443: True)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    monkeypatch.delenv("POS_HF_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.setenv("HF_HOME", str(d / "hf-home"))
    # Claude Code settings and command-line rules: never the real ones.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(d / "claude-config"))
    monkeypatch.setenv("POS_SETTINGS_FILE", str(d / "pos-settings.json"))
    from pos import perm_rules as _pr
    monkeypatch.setattr(_pr, "_SESSION", {"allow": [], "deny": []})
    monkeypatch.delenv("HF_TOKEN_PATH", raising=False)


@pytest.fixture(autouse=True)
def _no_personal_skills(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """The user's own ~/.config/pos/skills never leaks into a test."""
    from pos import agent

    monkeypatch.setattr(agent, "USER_SKILLS_DIR", tmp_path_factory.mktemp("no-personal-skills") / "skills")


@pytest.fixture(autouse=True)
def _forget_missing_endpoints():
    """models.py remembers endpoints that answered 404; not across tests."""
    from pos import models

    models._MISSING.clear()
    yield
    models._MISSING.clear()


@pytest.fixture(autouse=True)
def _trusted_folders_by_default(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Most tests run chats in a fresh temp folder and expect normal (trusted)
    behavior. Tests about trust itself opt out with
    `@pytest.mark.untrusted_folders`."""
    if request.node.get_closest_marker("untrusted_folders"):
        return
    from pos import app as app_mod

    monkeypatch.setattr(app_mod, "_folder_trusted", lambda folder: True)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "untrusted_folders: run without the default folder trust")
