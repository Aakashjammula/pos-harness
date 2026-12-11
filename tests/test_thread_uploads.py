"""Tests for per-thread attachment uploads (`data/uploads/<thread_id>/`)."""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import folders


def test_upload_and_serve_thread_pdf_and_image(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    client = TestClient(app_mod.app)

    pdf_bytes = b"%PDF-1.4 fake pdf content"
    r = client.post(
        "/attachments/upload",
        json={
            "name": "report.pdf",
            "mime": "application/pdf",
            "data": base64.b64encode(pdf_bytes).decode(),
        },
    )
    assert r.status_code == 200
    body = r.json()
    tid = body["thread_id"]
    assert tid
    assert body["kind"] == "file"
    assert body["name"] == "report.pdf"
    assert Path(body["path"]).is_file()
    assert Path(body["path"]).parent == folders.thread_uploads_dir(tid)

    # Fetch back via authenticated GET route.
    fetched = client.get(body["url"])
    assert fetched.status_code == 200
    assert fetched.content == pdf_bytes
    assert fetched.headers.get("x-content-type-options") == "nosniff"

    # Upload an image into the same thread.
    png_bytes = b"\x89PNG\r\n\x1a\nfake"
    r2 = client.post(
        "/attachments/upload",
        json={
            "thread_id": tid,
            "name": "shot.png",
            "mime": "image/png",
            "data": base64.b64encode(png_bytes).decode(),
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["thread_id"] == tid
    assert b2["kind"] == "image"
    assert client.get(b2["url"]).content == png_bytes

    # Cleanup removes the thread's upload directory.
    folders.delete_thread_uploads(tid)
    assert not Path(body["path"]).exists()


def test_upload_rejects_secret_names_and_traversal(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    client = TestClient(app_mod.app)

    r = client.post(
        "/attachments/upload",
        json={"name": ".env", "mime": "text/plain", "data": base64.b64encode(b"SECRET=1").decode()},
    )
    assert r.status_code == 400

    # Path traversal in GET is rejected.
    assert client.get("/sessions/abc/attachments/..").status_code in (400, 404)


def test_html_attachment_is_served_as_download(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    client = TestClient(app_mod.app)

    r = client.post(
        "/attachments/upload",
        json={"name": "page.html", "mime": "text/html", "data": base64.b64encode(b"<script>1</script>").decode()},
    )
    assert r.status_code == 200
    fetched = client.get(r.json()["url"])
    assert fetched.status_code == 200
    assert "attachment" in (fetched.headers.get("content-disposition") or "")


def test_new_chat_with_preuploaded_attachment_creates_session_and_reconstructs_url(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import config, db, models as models_mod

    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "checkpoint.db")
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setattr(models_mod, "lookup", lambda p, n: models_mod.ModelInfo(name=n, vision=False))
    app_mod.app.state.checkpointer = InMemorySaver()

    # Stop right before agent execution so we test session creation & attachment validation without a live model.
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop")))

    client = TestClient(app_mod.app)
    r = client.post(
        "/attachments/upload",
        json={"name": "spec.pdf", "mime": "application/pdf", "data": base64.b64encode(b"%PDF-1.4").decode()},
    )
    assert r.status_code == 200
    uploaded = r.json()
    tid = uploaded["thread_id"]

    # Send first chat turn using the pre-uploaded thread_id, passing a forged url/path to confirm server-side reconstruction.
    res = client.post(
        "/chat/stream",
        json={
            "message": "Summarize this PDF",
            "thread_id": tid,
            "chat_mode": True,
            "model": "lmstudio:test-model",
            "attachments": [
                {
                    "filename": uploaded["filename"],
                    "name": "spec.pdf",
                    "mime": "application/pdf",
                    "kind": "file",
                    "url": "javascript:alert(1)",
                    "path": "/etc/passwd",
                }
            ],
        },
    )
    assert res.status_code == 200

    # Session row must exist even though thread_id was provided on the first turn.
    session = client.get(f"/sessions/{tid}")
    assert session.status_code == 200
    turns = session.json()["turns"]
    assert len(turns) == 1
    att = turns[0]["attachments"][0]
    assert att["url"] == f"/sessions/{tid}/attachments/{uploaded['filename']}"
    assert att["path"] == uploaded["path"]

    # Reject Chat -> Code mode mismatch cleanly.
    proj = tmp_path / "proj"
    proj.mkdir()
    mismatch = client.post(
        "/chat/stream",
        json={"message": "hi", "thread_id": tid, "folder": str(proj), "chat_mode": False, "model": "lmstudio:test-model"},
    )
    assert "general chat" in mismatch.text

    # Reject forged / missing attachment filenames.
    bad = client.post(
        "/chat/stream",
        json={
            "message": "hi",
            "thread_id": tid,
            "chat_mode": True,
            "model": "lmstudio:test-model",
            "attachments": [{"filename": "does-not-exist.pdf", "name": "x", "url": "/x"}],
        },
    )
    assert "Attachment not found" in bad.text


def test_get_thread_attachment_rejects_symlink_inside_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    tid = "sym-test"
    uploads = folders.thread_uploads_dir(tid)
    real_file = uploads / "real.txt"
    real_file.write_text("hello", encoding="utf-8")
    link = uploads / "link.txt"
    link.symlink_to(real_file)

    client = TestClient(app_mod.app)
    assert client.get(f"/sessions/{tid}/attachments/real.txt").status_code == 200
    assert client.get(f"/sessions/{tid}/attachments/link.txt").status_code == 404
