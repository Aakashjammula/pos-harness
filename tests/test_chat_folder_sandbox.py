"""A chat keeps its folder, and carries its own sandbox level."""

from __future__ import annotations

from pathlib import Path

import json

import pytest
from fastapi.testclient import TestClient

from pos import agent as agent_mod
from pos import app as app_mod
from pos import config, db, sandbox
from pos import models as models_mod



def events(response) -> list[tuple[str, dict]]:
    """The (event, data) pairs of a server-sent-events body."""
    out = []
    for block in response.text.split("\n\n"):
        event, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:"):].strip())
        if event:
            out.append((event, data))
    return out


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
    return data


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> dict:
    """build_agent's keyword arguments; the run stops right after."""
    from langgraph.checkpoint.memory import InMemorySaver

    got: dict = {}

    def fake_build(*a, **k):
        got.update(k)
        raise RuntimeError("stop here")

    app_mod.app.state.checkpointer = InMemorySaver()
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", fake_build)
    monkeypatch.setattr(models_mod, "lookup", lambda p, n: models_mod.ModelInfo(name=n))
    return got


def insert_session(session_id: str, folder: str, level: str | None = None) -> None:
    conn = db.connect()
    try:
        conn.execute("INSERT INTO sessions (id, folder, title, sandbox_level) VALUES (?, ?, ?, ?)",
                     (session_id, folder, "t", level))
        conn.commit()
    finally:
        conn.close()


def stored_level(session_id: str) -> str | None:
    conn = db.connect()
    try:
        return conn.execute("SELECT sandbox_level FROM sessions WHERE id = ?", (session_id,)).fetchone()[0]
    finally:
        conn.close()


def post(client: TestClient, **body):
    return client.post("/chat/stream", json={"message": "hi", "model": "lmstudio:x", **body})


def test_a_chat_refuses_a_message_for_another_folder(tmp_path: Path, isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    insert_session("s", str(a))
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *x, **k: pytest.fail("agent was built"))
    r = post(TestClient(app_mod.app), thread_id="s", folder=str(b))
    assert events(r)[-1] == ("error", {"message": f"This chat belongs to another folder ({a}). Start a new chat to work in {b}."})


def test_a_new_chat_saves_its_level_and_the_agent_gets_it(tmp_path: Path, isolated_db: Path, seen: dict):
    r = post(TestClient(app_mod.app), folder=str(tmp_path), sandbox_level="packages")
    sid = dict(events(r))["session"]["id"]
    assert seen["sandbox_level"] == "packages"
    assert stored_level(sid) == "packages"


def test_a_chat_keeps_its_saved_level_when_none_is_sent(tmp_path: Path, isolated_db: Path, seen: dict):
    insert_session("s", str(tmp_path), "network")
    post(TestClient(app_mod.app), thread_id="s", folder=str(tmp_path))
    assert seen["sandbox_level"] == "network"


def test_a_level_sent_for_an_old_chat_replaces_the_saved_one(tmp_path: Path, isolated_db: Path, seen: dict):
    insert_session("s", str(tmp_path), "network")
    post(TestClient(app_mod.app), thread_id="s", folder=str(tmp_path), sandbox_level="strict")
    assert seen["sandbox_level"] == "strict"
    assert stored_level("s") == "strict"


def test_no_level_anywhere_leaves_it_to_pos_default(tmp_path: Path, isolated_db: Path, seen: dict):
    post(TestClient(app_mod.app), folder=str(tmp_path))
    assert seen["sandbox_level"] is None


@pytest.mark.parametrize("level", ["on", "off"])
def test_a_chat_turns_its_sandbox_on_or_off(tmp_path: Path, isolated_db: Path, seen: dict, level: str):
    # Claude Code's /sandbox switch, per chat; an untrusted folder stays on
    # whatever it sends (test_folder_trust).
    r = post(TestClient(app_mod.app), folder=str(tmp_path), sandbox_level=level)
    sid = dict(events(r))["session"]["id"]
    assert seen["sandbox_level"] == level and stored_level(sid) == level


def test_an_unknown_sandbox_level_is_refused(tmp_path: Path, isolated_db: Path, seen: dict):
    r = post(TestClient(app_mod.app), folder=str(tmp_path), sandbox_level="wide-open")
    assert r.status_code == 422
    assert seen == {}


def test_the_session_reports_its_level(tmp_path: Path, isolated_db: Path):
    insert_session("s", str(tmp_path), "local")
    assert TestClient(app_mod.app).get("/sessions/s").json()["sandbox_level"] == "local"


def test_network_follows_the_chats_level(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(True, ""))
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "strict")
    assert agent_mod.shell_has_network("network") is True
    assert agent_mod.shell_has_network("strict") is False
    assert agent_mod.shell_has_network() is False
    assert agent_mod.shell_network_limit("strict") == ""
    assert agent_mod.shell_network_limit("packages") != ""
