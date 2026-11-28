"""Chats are named from their first message, with no model call, and can be renamed."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pos import config, db, titles
from pos.app import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
    return data


def _title(session_id: str) -> str | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT title FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row["title"] if row else None
    finally:
        conn.close()


def test_new_chat_is_titled_from_its_first_message(tmp_path, client, isolated_db, monkeypatch):
    from pos import app as app_mod

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop here")))
    monkeypatch.setattr(titles, "generate", lambda *a, **k: pytest.fail("no model title without POS_TITLE_MODEL"))
    r = client.post(
        "/chat/stream",
        json={"message": "@src/app.py fix the login bug", "folder": str(tmp_path), "thread_id": None, "model": "lmstudio:x"},
    )
    session_id = r.text.split('"id": "')[1].split('"')[0]
    assert _title(session_id) == "Fix the login bug"


def test_rename_a_chat(client, isolated_db):
    conn = db.connect()
    conn.execute("INSERT INTO sessions (id, folder, title) VALUES ('a', '/x', 'old')")
    conn.commit()
    conn.close()
    r = client.patch("/sessions/a", json={"title": "  Login bug hunt  "})
    assert r.status_code == 200 and r.json() == {"id": "a", "title": "Login bug hunt"}
    assert _title("a") == "Login bug hunt"


@pytest.mark.parametrize("bad", ["", "   ", "x" * 101])
def test_rename_refuses_empty_or_long_titles(client, isolated_db, bad):
    conn = db.connect()
    conn.execute("INSERT INTO sessions (id, folder, title) VALUES ('a', '/x', 'old')")
    conn.commit()
    conn.close()
    assert client.patch("/sessions/a", json={"title": bad}).status_code == 422
    assert _title("a") == "old"


def test_rename_unknown_chat_is_404(client, isolated_db):
    assert client.patch("/sessions/nope", json={"title": "x"}).status_code == 404
