"""A chat's folder can vanish. The agent must never run anywhere else."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pos import db
from pos.app import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Points the app database at a throwaway folder."""
    data = tmp_path / "data"
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
    return data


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


def test_chat_refuses_a_folder_that_does_not_exist(tmp_path: Path, client: TestClient, isolated_db: Path):
    gone = tmp_path / "deleted"
    r = client.post("/chat/stream", json={"message": "hi", "folder": str(gone)})
    assert events(r) == [
        ("error", {"message": f"This chat's folder no longer exists: {gone}", "code": "folder_missing"})
    ]


def test_chat_refuses_when_no_folder_is_given(client: TestClient, isolated_db: Path):
    r = client.post("/chat/stream", json={"message": "hi"})
    assert events(r) == [("error", {"message": "Open a folder to start chatting.", "code": "no_folder"})]


def test_chat_refuses_a_file_where_the_folder_was(tmp_path: Path, client: TestClient, isolated_db: Path):
    f = tmp_path / "proj"
    f.write_text("x")
    r = client.post("/chat/stream", json={"message": "hi", "folder": str(f)})
    assert events(r)[0][1]["code"] == "folder_missing"


def test_chat_refuses_a_relative_folder(client: TestClient, isolated_db: Path):
    r = client.post("/chat/stream", json={"message": "hi", "folder": "src"})
    assert events(r)[0][1]["code"] == "folder_missing"


def test_refusal_creates_no_session(tmp_path: Path, client: TestClient, isolated_db: Path):
    client.post("/chat/stream", json={"message": "hi", "folder": str(tmp_path / "gone")})
    conn = db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    finally:
        conn.close()


def insert_session(session_id: str, folder: str | None) -> None:
    conn = db.connect()
    try:
        conn.execute("INSERT INTO sessions (id, folder, title) VALUES (?, ?, ?)", (session_id, folder, "t"))
        conn.commit()
    finally:
        conn.close()


def test_sessions_report_whether_their_folder_exists(tmp_path: Path, client: TestClient, isolated_db: Path):
    live = tmp_path / "live"
    live.mkdir()
    insert_session("a", str(live))
    insert_session("b", str(tmp_path / "gone"))
    rows = {r["id"]: r["folder_exists"] for r in client.get("/sessions").json()}
    assert rows == {"a": True, "b": False}


def test_recreate_makes_only_the_stored_folder(tmp_path: Path, client: TestClient, isolated_db: Path):
    target = tmp_path / "parent" / "proj"  # the parent is gone too
    insert_session("a", str(target))
    r = client.post("/sessions/a/recreate-folder")
    assert r.status_code == 200
    assert r.json() == {"folder": str(target)}
    assert target.is_dir()


def test_recreate_ignores_any_path_in_the_request(tmp_path: Path, client: TestClient, isolated_db: Path):
    insert_session("a", str(tmp_path / "proj"))
    client.post("/sessions/a/recreate-folder", json={"folder": str(tmp_path / "evil")})
    assert not (tmp_path / "evil").exists()
    assert (tmp_path / "proj").is_dir()


def test_recreate_refuses_a_session_without_a_folder(client: TestClient, isolated_db: Path):
    insert_session("a", None)
    r = client.post("/sessions/a/recreate-folder")
    assert r.status_code == 409
    assert r.json()["detail"] == "This chat has no folder to recreate."


def test_recreate_unknown_session_is_404(client: TestClient, isolated_db: Path):
    assert client.post("/sessions/nope/recreate-folder").status_code == 404


def test_recreate_refuses_when_a_file_sits_at_the_path(tmp_path: Path, client: TestClient, isolated_db: Path):
    (tmp_path / "proj").write_text("not a folder")
    insert_session("a", str(tmp_path / "proj"))
    r = client.post("/sessions/a/recreate-folder")
    assert r.status_code == 409
    assert r.json()["detail"] == "A file now sits where this chat's folder was."


def test_recreate_refuses_a_dangling_symlink_at_the_path(tmp_path: Path, client: TestClient, isolated_db: Path):
    (tmp_path / "proj").symlink_to(tmp_path / "nowhere")
    insert_session("a", str(tmp_path / "proj"))
    r = client.post("/sessions/a/recreate-folder")
    assert r.status_code == 409
    assert not (tmp_path / "nowhere").exists()


def test_recreate_reports_a_folder_it_cannot_create(tmp_path: Path, client: TestClient, isolated_db: Path):
    (tmp_path / "file").write_text("x")
    insert_session("a", str(tmp_path / "file" / "proj"))  # a parent is a file
    r = client.post("/sessions/a/recreate-folder")
    assert r.status_code == 409
    assert r.json()["detail"].startswith("Couldn't recreate the folder:")


def test_chat_rechecks_the_folder_right_before_the_agent_runs(
    tmp_path: Path, client: TestClient, isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    from pos import app as app_mod
    from pos import folders

    calls = {"n": 0}
    real = folders.require_folder

    def vanishes_after_first_check(folder):
        calls["n"] += 1
        if calls["n"] > 1:
            raise folders.FolderError("folder_missing", f"This chat's folder no longer exists: {folder}")
        return real(folder)

    monkeypatch.setattr(app_mod.folders, "require_folder", vanishes_after_first_check)
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *a, **k: pytest.fail("agent was built"))
    live = tmp_path / "live"
    live.mkdir()
    r = client.post("/chat/stream", json={"message": "hi", "folder": str(live), "model": "lmstudio:x"})
    assert events(r)[-1][1]["code"] == "folder_missing"
