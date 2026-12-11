"""Tests for Chat Mode Projects (storage, knowledge files, context builder, and REST routes)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pos import db, projects, routes_projects


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(routes_projects.router)
    return TestClient(app)


def test_project_crud():
    assert projects.list_projects() == []

    created = projects.create_project("Research Notes", "Cite primary sources.")
    assert created["id"].startswith("proj_")
    assert created["name"] == "Research Notes"
    assert created["instructions"] == "Cite primary sources."
    assert created["files"] == []

    fetched = projects.get_project(created["id"])
    assert fetched is not None
    assert fetched["name"] == "Research Notes"

    listed = projects.list_projects()
    assert [p["id"] for p in listed] == [created["id"]]

    updated = projects.update_project(created["id"], name="Updated Notes", instructions="Be concise.")
    assert updated is not None
    assert updated["name"] == "Updated Notes"
    assert updated["instructions"] == "Be concise."

    assert projects.delete_project(created["id"]) is True
    assert projects.delete_project(created["id"]) is False
    assert projects.get_project(created["id"]) is None
    assert projects.list_projects() == []


def test_project_validation_errors():
    with pytest.raises(ValueError):
        projects.create_project("   ")
    with pytest.raises(ValueError):
        projects.get_project("../bad")
    with pytest.raises(ValueError):
        projects.get_project("ab")  # too short (< 4 chars)
    with pytest.raises(ValueError):
        projects.get_project("UPPERCASE_ID")


def test_file_upload_delete_and_cleanup():
    proj = projects.create_project("Docs")
    pid = proj["id"]

    meta = projects.save_project_file(pid, "spec.md", b"# Spec\nHello world")
    assert meta["name"] == "spec.md"
    assert meta["size"] == len(b"# Spec\nHello world")

    files = projects.list_project_files(pid)
    assert len(files) == 1
    assert files[0]["name"] == "spec.md"
    assert (db.DB_DIR / "projects" / pid / "spec.md").is_file()

    # Over-limit file rejected (> 2 MB)
    with pytest.raises(ValueError, match="maximum size"):
        projects.save_project_file(pid, "huge.bin", b"x" * (projects.MAX_FILE_BYTES + 1))

    assert projects.delete_project_file(pid, "spec.md") is True
    assert projects.delete_project_file(pid, "spec.md") is False
    assert projects.list_project_files(pid) == []

    # Re-add file and verify delete_project removes the directory
    projects.save_project_file(pid, "keep.txt", b"bye")
    pdir = db.DB_DIR / "projects" / pid
    assert pdir.is_dir()
    assert projects.delete_project(pid) is True
    assert not pdir.exists()


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        ".",
        "..",
        "../secret.txt",
        "../../etc/passwd",
        "sub/file.txt",
        "sub\\file.txt",
        "foo..bar.txt",
        "null\x00byte.txt",
        "line\nbreak.txt",
    ],
)
def test_path_traversal_and_bad_filenames_rejected(bad_name: str):
    proj = projects.create_project("Security")
    pid = proj["id"]

    with pytest.raises(ValueError):
        projects.save_project_file(pid, bad_name, b"nope")

    with pytest.raises(ValueError):
        projects.delete_project_file(pid, bad_name)


@pytest.mark.parametrize("bad_id", ["../escape", "a/b/c", "proj/../x", "bad id!", "a" * 41])
def test_bad_project_id_rejected(bad_id: str):
    with pytest.raises(ValueError):
        projects.save_project_file(bad_id, "ok.txt", b"data")
    with pytest.raises(ValueError):
        projects.delete_project(bad_id)


def test_session_assignment_and_cascade_delete():
    p1 = projects.create_project("Alpha")
    p2 = projects.create_project("Beta")

    assert projects.get_session_project("sess-1") is None

    projects.assign_session("sess-1", p1["id"])
    assigned = projects.get_session_project("sess-1")
    assert assigned is not None and assigned["id"] == p1["id"]

    # Reassign to p2
    projects.assign_session("sess-1", p2["id"])
    assigned = projects.get_session_project("sess-1")
    assert assigned is not None and assigned["id"] == p2["id"]

    # Unassign
    projects.assign_session("sess-1", None)
    assert projects.get_session_project("sess-1") is None

    # Re-assign and verify cascade delete when project is deleted
    projects.assign_session("sess-1", p1["id"])
    projects.delete_project(p1["id"])
    assert projects.get_session_project("sess-1") is None


def test_build_project_context():
    assert projects.build_project_context("proj_doesnotexist") == ""

    empty_proj = projects.create_project("Empty")
    assert projects.build_project_context(empty_proj["id"]) == ""

    proj = projects.create_project("Product Launch", "Always write in crisp bullet points.")
    pid = proj["id"]
    projects.save_project_file(pid, "notes.md", b"Launch date is Q3.\nTarget audience: developers.")
    projects.save_project_file(pid, "image.bin", b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")

    ctx = projects.build_project_context(pid)
    assert "Active Project: Product Launch" in ctx
    assert "Always write in crisp bullet points." in ctx
    assert "notes.md" in ctx
    assert "Launch date is Q3." in ctx
    assert "image.bin" in ctx
    assert "binary or non-UTF-8 file omitted" in ctx
    assert len(ctx) <= projects.MAX_CONTEXT_CHARS

    # Large files are truncated to stay within ~12,000 chars
    big_proj = projects.create_project("Big", "Follow the manual.")
    projects.save_project_file(big_proj["id"], "manual.txt", ("A" * 25_000).encode("utf-8"))
    big_ctx = projects.build_project_context(big_proj["id"])
    assert len(big_ctx) <= projects.MAX_CONTEXT_CHARS
    assert "[...truncated]" in big_ctx


def test_projects_routes_end_to_end():
    client = _client()

    # Create
    r = client.post("/projects", json={"name": "Design System", "instructions": "Use Tailwind tokens."})
    assert r.status_code == 200
    proj = r.json()["project"]
    pid = proj["id"]

    # List & Get
    r = client.get("/projects")
    assert r.status_code == 200
    assert len(r.json()["projects"]) == 1

    r = client.get(f"/projects/{pid}")
    assert r.status_code == 200
    assert r.json()["project"]["name"] == "Design System"

    # Patch
    r = client.patch(f"/projects/{pid}", json={"name": "Design System v2"})
    assert r.status_code == 200
    assert r.json()["project"]["name"] == "Design System v2"

    # Upload file
    r = client.post(
        f"/projects/{pid}/files",
        files={"file": ("tokens.json", b'{"accent": "#297AFF"}', "application/json")},
    )
    assert r.status_code == 200
    assert r.json()["file"]["name"] == "tokens.json"
    assert len(r.json()["files"]) == 1

    # Path traversal via multipart filename rejected
    r = client.post(
        f"/projects/{pid}/files",
        files={"file": ("../evil.txt", b"boom", "text/plain")},
    )
    assert r.status_code == 400

    # Oversized upload rejected with 413
    r = client.post(
        f"/projects/{pid}/files",
        files={"file": ("too_big.txt", b"x" * (projects.MAX_FILE_BYTES + 10), "text/plain")},
    )
    assert r.status_code == 413

    # Assign & fetch session project
    r = client.post("/projects/assign", json={"session_id": "thread-42", "project_id": pid})
    assert r.status_code == 200
    assert r.json()["project_id"] == pid

    r = client.get("/projects/session/thread-42")
    assert r.status_code == 200
    assert r.json()["project"]["id"] == pid

    # Unassign
    r = client.post("/projects/assign", json={"session_id": "thread-42", "project_id": None})
    assert r.status_code == 200
    assert r.json()["project_id"] is None

    # Delete file
    r = client.delete(f"/projects/{pid}/files/tokens.json")
    assert r.status_code == 200
    assert r.json()["files"] == []

    # Delete project
    r = client.delete(f"/projects/{pid}")
    assert r.status_code == 200
    assert r.json()["deleted"] is True

    r = client.get(f"/projects/{pid}")
    assert r.status_code == 404
