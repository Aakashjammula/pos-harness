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
