"""Tests for voice mode listening model catalog, download, and status."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from pos.app import app
from pos.voice import download as voice_download
from pos.voice import live as voice_live
from pos.voice.live import assets


def test_catalog_has_two_assets():
    items = assets.catalog()
    ids = {item["id"] for item in items}
    assert ids == {"silero-vad", "smart-turn-v3"}
    for item in items:
        assert item.get("name")
        assert item.get("repo")
        assert item.get("file")
        assert item.get("size") and int(item["size"]) > 0
        assert item.get("sha256") and len(item["sha256"]) == 64
        assert item.get("license")


def test_status_not_ready_when_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(voice_live, "MODELS_DIR", tmp_path)
    inst = assets.installed()
    assert inst == {"silero-vad": False, "smart-turn-v3": False}

    client = TestClient(app)
    resp = client.get("/voice/live/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ready"] is False
    assert data["installed"] == {"silero-vad": False, "smart-turn-v3": False}
    assert {m["id"] for m in data["models"]} == {"silero-vad", "smart-turn-v3"}


def test_download_writes_into_voice_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(voice_live, "MODELS_DIR", tmp_path)

    payloads = {
        "silero-vad": b"silero-onnx-bytes-12345",
        "smart-turn-v3": b"smart-turn-onnx-bytes-67890",
    }
    fake_catalog = [
        {
            "id": "silero-vad",
            "name": "Silero VAD",
            "repo": "onnx-community/silero-vad",
            "file": "onnx/model.onnx",
            "size": len(payloads["silero-vad"]),
            "sha256": hashlib.sha256(payloads["silero-vad"]).hexdigest(),
            "license": "MIT",
        },
        {
            "id": "smart-turn-v3",
            "name": "Smart Turn v3",
            "repo": "pipecat-ai/smart-turn-v3",
            "file": "smart-turn-v3.2-cpu.onnx",
            "size": len(payloads["smart-turn-v3"]),
            "sha256": hashlib.sha256(payloads["smart-turn-v3"]).hexdigest(),
            "license": "BSD-2-Clause",
        },
    ]
    monkeypatch.setattr(assets, "catalog", lambda: list(fake_catalog))

    def _handler(request: httpx.Request) -> httpx.Response:
        if "silero-vad" in str(request.url):
            data = payloads["silero-vad"]
        else:
            data = payloads["smart-turn-v3"]
        return httpx.Response(200, content=data, headers={"content-length": str(len(data))})

    transport = httpx.MockTransport(_handler)

    for asset_id in ("silero-vad", "smart-turn-v3"):
        events = list(assets.download(asset_id, transport=transport))
        assert events[-1]["status"] == "done"
        entry = next(m for m in fake_catalog if m["id"] == asset_id)
        expected_path = tmp_path / asset_id / entry["file"]
        assert expected_path.is_file()
        assert expected_path.read_bytes() == payloads[asset_id]
        assert assets.path(asset_id) == expected_path

    assert assets.installed() == {"silero-vad": True, "smart-turn-v3": True}

    client = TestClient(app)
    resp = client.get("/voice/live/status")
    assert resp.status_code == 200
    assert resp.json()["ready"] is True


def test_download_rejects_bad_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(voice_live, "MODELS_DIR", tmp_path)
    good = b"expected-bytes"
    bad = b"corrupted-byte"
    fake_catalog = [
        {
            "id": "silero-vad",
            "name": "Silero VAD",
            "repo": "onnx-community/silero-vad",
            "file": "onnx/model.onnx",
            "size": len(good),
            "sha256": hashlib.sha256(good).hexdigest(),
            "license": "MIT",
        },
    ]
    monkeypatch.setattr(assets, "catalog", lambda: list(fake_catalog))

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, content=bad, headers={"content-length": str(len(bad))})
    )
    with pytest.raises(voice_download.DownloadError, match="SHA-256"):
        list(assets.download("silero-vad", transport=transport))

    assert not assets.path("silero-vad").exists()


def test_download_route_streams_sse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(voice_live, "MODELS_DIR", tmp_path)

    def _fake_download(asset_id: str, **kwargs):
        assert asset_id == "silero-vad"
        yield {"status": "downloading", "downloaded_bytes": 5, "total_bytes": 10, "percent": 50.0}
        yield {"status": "done", "downloaded_bytes": 10, "total_bytes": 10, "percent": 100.0, "path": "/tmp/x"}

    monkeypatch.setattr(assets, "download", _fake_download)

    client = TestClient(app)
    resp = client.post("/voice/live/download", json={"id": "silero-vad"})
    assert resp.status_code == 200
    assert "event: progress" in resp.text
    assert "event: done" in resp.text

    bad = client.post("/voice/live/download", json={"id": "does-not-exist"})
    assert bad.status_code == 404
