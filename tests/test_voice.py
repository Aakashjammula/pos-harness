"""Tests for local voice input (settings, downloads, runtime, routes, guards)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from pos import guards, voice
from pos.app import app
from pos.voice import download as voice_download
from pos.voice import recordings as voice_recordings
from pos.voice import runtime as voice_runtime
from pos.voice import settings as voice_settings


def _make_wav(duration_s: float = 0.5, rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    n_frames = int(duration_s * rate)
    samples = np.zeros(n_frames * channels, dtype=np.int16)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


class _FakeRuntime(voice_runtime.Runtime):
    id = "transcribe_cpp"

    def __init__(self, *, available: bool = True, has_gpu: bool = True, reply: str = "hello world"):
        self._available = available
        self._has_gpu = has_gpu
        self.reply = reply
        self.loaded: list[tuple[Path, str]] = []
        self.calls: list[dict[str, Any]] = []
        self.unloaded = 0

    def available(self) -> bool:
        return self._available

    def devices(self) -> list[dict[str, Any]]:
        if not self._available:
            return []
        devs = [{"id": "0", "name": "CPU", "type": "cpu", "backend": "cpu"}]
        if self._has_gpu:
            devs.insert(0, {"id": "1", "name": "RTX 4060", "type": "gpu", "backend": "vulkan"})
        return devs

    def load(self, model_path: Path, device: str = "auto") -> str:
        if not self._available:
            raise voice_runtime.RuntimeUnavailableError("not installed")
        if device == "gpu" and not self._has_gpu:
            raise voice_runtime.DeviceUnavailableError("No GPU available; switch to CPU.")
        self.loaded.append((model_path, device))
        if device == "cpu" or not self._has_gpu:
            return "CPU"
        return "Vulkan: RTX 4060"

    def transcribe(self, pcm16k: np.ndarray, language: str | None = None, mode: str = "clean") -> str:
        self.calls.append({"samples": len(pcm16k), "language": language, "mode": mode})
        return self.reply

    def unload(self) -> None:
        self.unloaded += 1


@pytest.fixture(autouse=True)
def _isolated_voice_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path / "models" / "stt")
    monkeypatch.setattr(voice_settings, "SETTINGS_PATH", tmp_path / "voice.json")
    monkeypatch.setattr(voice_recordings, "RECORDINGS_DIR", tmp_path / "voice-recordings")
    voice_runtime.set_runtime_override(None)
    yield
    voice_runtime.set_runtime_override(None)


def _install_fake_model(model: dict[str, Any], content: bytes = b"fake-gguf") -> Path:
    path = voice_download.model_file_path(model)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_settings_round_trip_and_validation():
    client = TestClient(app)
    r = client.get("/voice/settings")
    assert r.status_code == 200
    assert r.json()["source"] is None
    assert r.json()["keep_recordings"] is False
    assert r.json()["language"] == "en"

    r2 = client.put(
        "/voice/settings",
        json={"source": "local", "device": "cpu", "language": "fr", "mode": "verbatim", "keep_recordings": True},
    )
    assert r2.status_code == 200
    data = r2.json()
    assert data["source"] == "local"
    assert data["device"] == "cpu"
    assert data["language"] == "fr"
    assert data["mode"] == "verbatim"
    assert data["keep_recordings"] is True

    assert client.get("/voice/settings").json() == data

    # Invalid value -> 400
    assert client.put("/voice/settings", json={"device": "tpu"}).status_code == 400
    assert client.put("/voice/settings", json={"source": "cloud"}).status_code == 400


def test_status_and_transcribe_when_extra_missing():
    voice_runtime.set_runtime_override(_FakeRuntime(available=False))
    client = TestClient(app)

    r = client.get("/voice/status")
    assert r.status_code == 200
    body = r.json()
    assert body["extra_installed"] is False
    assert "uv sync --extra voice" in body["install_commands"]["uv"]
    assert body["devices"] == []

    r_tr = client.post("/voice/transcribe", files={"file": ("clip.wav", _make_wav(), "audio/wav")})
    assert r_tr.status_code == 503
    assert "uv sync --extra voice" in r_tr.json()["detail"]


def test_transcribe_with_fake_runtime_caps_and_recordings(monkeypatch):
    fake = _FakeRuntime(available=True, has_gpu=True, reply="testing one two")
    voice_runtime.set_runtime_override(fake)
    model = voice.default_model()
    payload = b"x" * 128
    monkeypatch.setattr(voice, "get_model", lambda _id=None: {**model, "size_bytes": len(payload)})
    monkeypatch.setattr(voice, "default_model", lambda: {**model, "size_bytes": len(payload)})
    _install_fake_model(model, payload)

    client = TestClient(app)

    # Transcribe with keep_recordings=False (default)
    r = client.post("/voice/transcribe", files={"file": ("clip.wav", _make_wav(0.5), "audio/wav")})
    assert r.status_code == 200
    out = r.json()
    assert out["text"] == "testing one two"
    assert out["device"] == "Vulkan: RTX 4060"
    assert out["duration_seconds"] == 0.5
    assert voice_recordings.stats()["count"] == 0

    # Turn keep_recordings ON
    assert client.put("/voice/settings", json={"keep_recordings": True}).status_code == 200
    r2 = client.post("/voice/transcribe", files={"file": ("clip.wav", _make_wav(0.5), "audio/wav")})
    assert r2.status_code == 200
    st = voice_recordings.stats()
    assert st["count"] == 1
    assert st["size_bytes"] > 0

    # test=1 does not save recording
    r_test = client.post("/voice/transcribe?test=1", files={"file": ("clip.wav", _make_wav(0.5), "audio/wav")})
    assert r_test.status_code == 200
    assert voice_recordings.stats()["count"] == 1

    # Delete all recordings
    r_del = client.delete("/voice/recordings")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] == 1
    assert voice_recordings.stats()["count"] == 0

    # Duration cap (> 125s) rejected
    long_wav = _make_wav(130.0)
    r_long = client.post("/voice/transcribe", files={"file": ("long.wav", long_wav, "audio/wav")})
    assert r_long.status_code == 400
    assert "too long" in r_long.json()["detail"].lower()

    # Corrupt WAV rejected
    r_bad = client.post("/voice/transcribe", files={"file": ("bad.wav", b"not-a-wav", "audio/wav")})
    assert r_bad.status_code == 400


def test_gpu_unavailable_error(monkeypatch):
    fake = _FakeRuntime(available=True, has_gpu=False)
    voice_runtime.set_runtime_override(fake)
    model = voice.default_model()
    payload = b"y" * 64
    monkeypatch.setattr(voice, "get_model", lambda _id=None: {**model, "size_bytes": len(payload)})
    monkeypatch.setattr(voice, "default_model", lambda: {**model, "size_bytes": len(payload)})
    _install_fake_model(model, payload)

    client = TestClient(app)
    r = client.post("/voice/transcribe?device=gpu", files={"file": ("clip.wav", _make_wav(0.2), "audio/wav")})
    assert r.status_code == 400
    assert "cpu" in r.json()["detail"].lower()


def test_voice_routes_require_auth():
    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.get("/voice/settings").status_code == 401
    assert stranger.get("/voice/status").status_code == 401
    assert stranger.put("/voice/settings", json={"device": "cpu"}).status_code == 401
    assert stranger.delete("/voice/recordings").status_code == 401
    assert stranger.delete("/voice/model").status_code == 401


def test_download_progress_resume_failure_and_sha_mismatch():
    data = b"0123456789abcdef" * 100
    sha = hashlib.sha256(data).hexdigest()
    model = {
        "id": "test-model",
        "label": "Test",
        "runtime": "transcribe_cpp",
        "repo": "org/repo",
        "file": "model.gguf",
        "size_bytes": len(data),
        "sha256": sha,
    }

    # 1) Interrupted mid-download leaves .partial intact
    part_path = voice_download.partial_file_path(model)
    part_path.parent.mkdir(parents=True, exist_ok=True)
    part_path.write_bytes(data[:400])

    seen_ranges: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        seen_ranges.append(rng)
        if rng == "bytes=400-":
            rest = data[400:]
            return httpx.Response(206, content=rest, headers={"Content-Length": str(len(rest))})
        return httpx.Response(200, content=data, headers={"Content-Length": str(len(data))})

    events = list(voice_download.download_model(model, transport=httpx.MockTransport(handler)))
    assert seen_ranges == ["bytes=400-"]
    assert any(e["status"] == "verifying" for e in events)
    assert events[-1]["status"] == "done"
    assert voice_download.is_installed(model)
    assert not part_path.exists()

    # 2) Delete model
    assert voice_download.delete_model(model) is True
    assert not voice_download.is_installed(model)

    # 3) SHA-256 mismatch discards .partial
    bad_model = {**model, "sha256": "0" * 64}
    with pytest.raises(voice_download.DownloadError, match="SHA-256"):
        list(voice_download.download_model(bad_model, transport=httpx.MockTransport(handler)))
    assert not voice_download.partial_file_path(bad_model).exists()
    assert not voice_download.model_file_path(bad_model).exists()


def test_recordings_folder_is_blocked_for_agent_tools():
    assert guards.is_secret_path("/home/user/.config/pos/voice-recordings/20261213.wav")
    assert guards.is_secret_path(".config/pos/voice-recordings/clip.json")

    req = type("Req", (), {
        "tool_call": {
            "id": "call-1",
            "name": "read_file",
            "args": {"file_path": ".config/pos/voice-recordings/20261213.json"},
        }
    })()
    refused = guards._check(req, root="/home/user")
    assert refused is not None
    assert "Refused" in refused.content


@pytest.mark.skipif(not os.environ.get("POS_LIVE_VOICE_TEST"), reason="Set POS_LIVE_VOICE_TEST=1 to run live STT test")
def test_live_transcribe_cpp():
    rt = voice_runtime.TranscribeCppRuntime()
    assert rt.available(), "Install with: uv sync --extra voice"
    model = voice.default_model()
    assert voice_download.is_installed(model), "Download the model first"
    pcm, _ = voice_runtime.decode_wav_to_pcm16k(_make_wav(1.0))
    rt.load(voice_download.model_file_path(model), "cpu")
    text = rt.transcribe(pcm, language="en", mode="clean")
    assert isinstance(text, str)
