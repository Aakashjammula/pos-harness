"""Attachments: images go to vision models as image blocks; documents are
saved into the open folder's uploads/ and read by the agent's own tools."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config
from pos import folders
from pos import models as models_mod

H = {"host": "localhost:8000", "origin": "http://localhost:8000"}
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    app_mod.app.state.checkpointer = InMemorySaver()
    return TestClient(app_mod.app)


def _capture(monkeypatch, vision: bool) -> dict:
    seen: dict = {}

    class Graph:
        def get_state(self, cfg):
            class S:
                values: dict = {}
                interrupts: tuple = ()
            return S()

        def stream_events(self, agent_input, **kw):
            seen["input"] = agent_input
            raise RuntimeError("stop here")

    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *a, **k: Graph())
    monkeypatch.setattr(models_mod, "lookup", lambda p, n: models_mod.ModelInfo(name=n, vision=vision))
    return seen


def test_image_goes_to_a_vision_model_as_an_image_block(client, tmp_path, monkeypatch):
    seen = _capture(monkeypatch, vision=True)
    client.post("/chat/stream", headers=H, json={
        "message": "what is this?", "folder": str(tmp_path), "model": "lmstudio:qwen3.5-4b",
        "images": [{"name": "shot.png", "mime": "image/png", "data": PNG}],
    })
    content = seen["input"]["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "what is this?"}
    assert content[1] == {"type": "image", "base64": PNG, "mime_type": "image/png"}


def test_image_only_message_is_allowed(client, tmp_path, monkeypatch):
    seen = _capture(monkeypatch, vision=True)
    client.post("/chat/stream", headers=H, json={
        "message": "", "folder": str(tmp_path), "model": "lmstudio:qwen3.5-4b",
        "images": [{"name": "shot.png", "mime": "image/png", "data": PNG}],
    })
    assert seen["input"]["messages"][0]["content"][-1]["type"] == "image"


def test_model_without_vision_is_told_no(client, tmp_path, monkeypatch):
    _capture(monkeypatch, vision=False)
    r = client.post("/chat/stream", headers=H, json={
        "message": "what is this?", "folder": str(tmp_path), "model": "lmstudio:spark-x2.6-4b",
        "images": [{"name": "shot.png", "mime": "image/png", "data": PNG}],
    })
    assert "can't see images" in r.text


def test_model_without_vision_gets_the_image_as_text_when_set(client, tmp_path, monkeypatch):
    from pos import image_reader, mcp

    seen = _capture(monkeypatch, vision=False)
    monkeypatch.setattr(mcp, "load_settings", lambda: {"image_reader": "ocr", "ocr_model": ""})
    monkeypatch.setattr(image_reader, "_tesseract", lambda data, mime: "TOTAL 42")
    client.post("/chat/stream", headers=H, json={
        "message": "what is this?", "folder": str(tmp_path), "model": "lmstudio:spark-x2.6-4b",
        "images": [{"name": "shot.png", "mime": "image/png", "data": PNG}],
    })
    content = seen["input"]["messages"][0]["content"]
    assert isinstance(content, str) and content.startswith("what is this?") and "TOTAL 42" in content and "shot.png" in content


def test_non_image_type_is_refused(client, tmp_path, monkeypatch):
    _capture(monkeypatch, vision=True)
    r = client.post("/chat/stream", headers=H, json={
        "message": "x", "folder": str(tmp_path), "model": "lmstudio:qwen3.5-4b",
        "images": [{"name": "a.svg", "mime": "image/svg+xml", "data": PNG}],
    })
    assert r.status_code == 422


def test_document_upload_lands_in_uploads(client, tmp_path):
    folders.remember(str(tmp_path))  # the user opened it
    data = base64.b64encode(b"%PDF-1.4 hello").decode()
    r = client.post("/fs/upload", headers=H, json={"folder": str(tmp_path), "name": "report.pdf", "data": data})
    assert r.json()["path"] == "uploads/report.pdf"
    assert (tmp_path / "uploads" / "report.pdf").read_bytes() == b"%PDF-1.4 hello"
    # a second file of the same name doesn't overwrite the first
    r2 = client.post("/fs/upload", headers=H, json={"folder": str(tmp_path), "name": "report.pdf", "data": data})
    assert r2.json()["path"] == "uploads/report-2.pdf"


@pytest.mark.parametrize("name", ["../escape.txt", ".env", "id_rsa", "/etc/passwd"])
def test_upload_names_are_made_safe(client, tmp_path, name):
    folders.remember(str(tmp_path))  # the user opened it
    data = base64.b64encode(b"x").decode()
    r = client.post("/fs/upload", headers=H, json={"folder": str(tmp_path), "name": name, "data": data})
    if r.status_code == 200:
        saved = tmp_path / r.json()["path"]
        assert saved.resolve().parent == (tmp_path / "uploads").resolve()
    else:
        assert r.status_code == 400  # secret-looking names are refused
    assert not (tmp_path.parent / "escape.txt").exists()


def test_models_report_vision(monkeypatch):
    info = models_mod.ModelInfo(name="x", vision=True)
    assert info.vision is True
