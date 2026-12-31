"""Tests for local voice input (settings, downloads, runtime, routes, guards)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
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
    # A quiet tone, not silence: silent clips are skipped before the model.
    t = np.arange(n_frames * channels) / rate
    samples = (3000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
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

    def load(self, model_path: Path, device: str = "auto", need_bytes: int | None = None) -> str:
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


def _fake_model(model: dict[str, Any], payload: bytes) -> dict[str, Any]:
    out = {**model, "size_bytes": len(payload), "sha256": ""}
    if out.get("files"):
        out["files"] = [{"path": f["path"], "size_bytes": len(payload), "sha256": ""} for f in out["files"]]
    return out


def _install_fake_model(model: dict[str, Any], content: bytes = b"fake-gguf") -> Path:
    if model.get("files"):
        mdir = voice_download.model_dir(model)
        for f in model["files"]:
            p = mdir / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content)
        return mdir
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
    assert "uv sync --group voice" in body["install_commands"]["uv"]
    assert body["devices"] == []

    r_tr = client.post("/voice/transcribe", files={"file": ("clip.wav", _make_wav(), "audio/wav")})
    assert r_tr.status_code == 503
    assert "uv sync --group voice" in r_tr.json()["detail"]


def test_transcribe_with_fake_runtime_caps_and_recordings(monkeypatch):
    fake = _FakeRuntime(available=True, has_gpu=True, reply="testing one two")
    voice_runtime.set_runtime_override(fake)
    payload = b"x" * 128
    model = _fake_model(voice.default_model(), payload)
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: model)
    monkeypatch.setattr(voice, "default_model", lambda _quant=None: model)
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
    payload = b"y" * 64
    model = _fake_model(voice.default_model(), payload)
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: model)
    monkeypatch.setattr(voice, "default_model", lambda _quant=None: model)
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


def test_only_pos_recordings_folder_is_blocked(tmp_path):
    # A project folder that happens to share the name stays readable.
    assert not guards.is_secret_path("proj/data/voice-recordings/clip.wav")
    assert not guards.is_secret_dir("proj/data/voice-recordings")
    assert guards.is_secret_dir("/home/user/.config/pos/voice-recordings")

    from pos import sandbox

    (tmp_path / "data" / "voice-recordings").mkdir(parents=True)
    (tmp_path / ".config" / "pos" / "voice-recordings").mkdir(parents=True)
    _files, dirs = sandbox._secrets(tmp_path)
    assert tmp_path / ".config" / "pos" / "voice-recordings" in dirs
    assert tmp_path / "data" / "voice-recordings" not in dirs


def test_download_cancel_keeps_partial_for_resume():
    import threading

    data = b"x" * (voice_download._CHUNK_SIZE * 3)
    model = {"id": "cancel-model", "repo": "org/repo", "file": "m.gguf", "size_bytes": len(data), "sha256": ""}
    cancel = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=data, headers={"Content-Length": str(len(data))})

    gen = voice_download.download_model(model, transport=httpx.MockTransport(handler), cancel=cancel)
    assert next(gen)["status"] == "downloading"
    cancel.set()
    with pytest.raises(voice_download.DownloadCancelled):
        list(gen)
    assert not voice_download.is_installed(model)


def test_second_download_of_same_model_is_refused(monkeypatch):
    from pos import routes_voice

    model = {"id": "busy-model", "repo": "org/repo", "file": "m.gguf", "size_bytes": 1, "sha256": ""}
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: {**model, "quant": "Q8_0"})
    routes_voice._DOWNLOADING.add("busy-model:Q8_0")
    try:
        r = TestClient(app).post("/voice/model/download")
        assert r.status_code == 409
    finally:
        routes_voice._DOWNLOADING.discard("busy-model:Q8_0")


@pytest.mark.skipif(not os.environ.get("POS_LIVE_VOICE_TEST"), reason="Set POS_LIVE_VOICE_TEST=1 to run live STT test")
def test_live_transcribe_cpp():
    rt = voice_runtime.TranscribeCppRuntime()
    assert rt.available(), "Install with: uv sync --group voice"
    model = voice.default_model()
    assert voice_download.is_installed(model), "Download the model first"
    pcm, _ = voice_runtime.decode_wav_to_pcm16k(_make_wav(1.0))
    rt.load(voice_download.model_file_path(model), "cpu")
    text = rt.transcribe(pcm, language="en", mode="clean")
    assert isinstance(text, str)


def test_auto_device_prefers_roomy_discrete_gpu():
    from types import SimpleNamespace as NS

    rt = voice_runtime.TranscribeCppRuntime()

    def mod(*devs):
        return NS(backends=lambda: list(devs))

    igpu = NS(name="Vulkan0", description="Intel Iris Xe", device_type="igpu", memory_free=8_000_000_000, memory_total=12_000_000_000)
    dgpu_full = NS(name="Vulkan1", description="RTX 4060", device_type="gpu", memory_free=900_000_000, memory_total=8_000_000_000)
    dgpu_free = NS(name="Vulkan1", description="RTX 4060", device_type="gpu", memory_free=6_000_000_000, memory_total=8_000_000_000)
    cpu = NS(name="CPU", description="i7", device_type="cpu", memory_free=None, memory_total=None)

    # Discrete GPU with room wins over the integrated one listed first.
    assert rt._pick_backend(mod(igpu, dgpu_free, cpu), "auto")[1] == "RTX 4060 (Vulkan)"
    # A nearly full discrete GPU falls back to CPU, never to the iGPU.
    assert rt._pick_backend(mod(igpu, dgpu_full, cpu), "auto")[1] == "CPU"
    # Forcing GPU still picks the discrete one.
    assert rt._pick_backend(mod(igpu, dgpu_full, cpu), "gpu")[1] == "RTX 4060 (Vulkan)"
    labels = {d["name"]: d["label"] for d in [rt._describe_device(igpu, 0)]}
    assert labels == {"Vulkan0": "Intel Iris Xe"}


def test_model_gets_backend_kind_and_device_separately():
    from types import SimpleNamespace as NS

    class Model:  # same keyword-only shape as transcribe_cpp.Model
        def __init__(self, path, *, backend="auto", device=None):
            pass

    mod = NS(Model=Model)
    dev = NS(name="Vulkan1", kind="vulkan")
    assert voice_runtime._model_kwargs(mod, dev) == {"backend": "vulkan", "device": dev}
    assert voice_runtime._model_kwargs(mod, "cpu") == {"backend": "cpu"}
    assert voice_runtime._model_kwargs(mod, None) == {}


def test_silence_is_not_sent_to_the_model():
    assert voice_runtime.is_silent(np.zeros(16000, dtype=np.float32))
    assert voice_runtime.is_silent(np.full(16000, 0.001, dtype=np.float32))
    t = np.arange(16000, dtype=np.float32) / 16000
    assert not voice_runtime.is_silent((0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32))


def test_run_passes_transcript_style_and_skips_timestamps():
    seen: dict[str, Any] = {}

    class Session:  # keyword shape of transcribe_cpp.Session.run
        def run(self, pcm, *, language=None, timestamps="auto", transcript_style="default"):
            seen.update(language=language, timestamps=timestamps, transcript_style=transcript_style)
            return type("R", (), {"text": " hi "})()

    rt = voice_runtime.TranscribeCppRuntime()
    pcm = np.zeros(1600, dtype=np.float32)
    assert rt._run(Session(), pcm, "en", "clean") == "hi"
    assert seen == {"language": "en", "timestamps": "none", "transcript_style": "clean"}
    rt._run(Session(), pcm, "auto", "verbatim")
    assert seen["transcript_style"] == "verbatim" and seen["language"] is None


def test_quiet_speech_after_a_pause_is_not_silence():
    t = np.arange(16000, dtype=np.float32) / 16000
    quiet_word = (0.02 * np.sin(2 * np.pi * 200 * t[:4000])).astype(np.float32)  # ~-37 dBFS, 0.25 s
    clip = np.concatenate([np.zeros(48000, dtype=np.float32), quiet_word])  # 3 s pause first
    assert not voice_runtime.is_silent(clip)
    assert voice_runtime.level_db(voice_runtime.peak_level(clip)) > -40


def test_model_catalog_entries_are_complete():
    import re

    models = voice.load_models()
    assert models[0]["id"] == "cohere-transcribe-2.0-nano"  # default model
    ids = [m["id"] for m in models]
    assert len(ids) == len(set(ids))
    for m in models:
        assert m["runtime"] in {"transcribe_cpp", "tinyasr_litert"}, m["id"]
        if m["runtime"] == "transcribe_cpp":
            assert m["repo"].startswith("handy-computer/"), m["id"]
        assert m["languages"], m["id"]
        assert set(m["roles"]) <= {"draft", "final"} and m["roles"], m["id"]
        assert m["tier"] in {"low", "mid", "high", "very_high"}, m["id"]
        assert ("draft" not in m["roles"]) or m["streaming"], m["id"]
        quants = [v["quant"] for v in m["variants"]]
        assert m["default_quant"] in quants and len(quants) == len(set(quants)), m["id"]
        for v in m["variants"]:
            if "files" in v:
                assert v["files"], (m["id"], v["quant"])
                for f in v["files"]:
                    assert re.fullmatch(r"[0-9a-f]{64}", f["sha256"]), (m["id"], v["quant"], f["path"])
                    assert f["size_bytes"] > 0, (m["id"], v["quant"], f["path"])
            else:
                assert re.fullmatch(r"[0-9a-f]{64}", v["sha256"]), (m["id"], v["quant"])
                assert v["size_bytes"] > 0 and v["file"].endswith(".gguf"), (m["id"], v["quant"])


def test_choosing_a_size_resolves_file_and_migrates_old_folder(tmp_path):
    nano = voice.get_model("cohere-transcribe-2.0-nano-q8")  # former id still works
    assert nano["id"] == "cohere-transcribe-2.0-nano" and nano["quant"] == "Q8_0"
    small = voice.get_model("cohere-transcribe-2.0-nano", "q4_k_m")
    assert small["quant"] == "Q4_K_M" and small["file"].endswith("Q4_K_M.gguf")
    assert small["size_bytes"] < nano["size_bytes"]
    assert voice.get_model("cohere-transcribe-2.0-nano", "NOPE")["quant"] == "Q8_0"

    old = voice.MODELS_DIR / "cohere-transcribe-2.0-nano-q8"
    old.mkdir(parents=True)
    (old / nano["file"]).write_bytes(b"x")
    assert voice_download.model_file_path(nano).read_bytes() == b"x"
    assert not old.exists()

    saved = voice_settings.save({"quant": "q5_k_m"})
    assert saved["quant"] == "Q5_K_M"
    listing = TestClient(app).get("/voice/models").json()
    nano_entry = next(m for m in listing if m["id"] == "cohere-transcribe-2.0-nano")
    assert {v["quant"] for v in nano_entry["variants"]} >= {"Q4_K_M", "Q8_0"}


def test_download_falls_back_to_mirror_and_resumes(monkeypatch):
    data = b"abcdefgh" * 200
    model = {
        "id": "m1", "repo": "org/gone", "revision": "abc123", "file": "m.gguf",
        "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
    }
    monkeypatch.setenv("POS_VOICE_MIRRORS", "me/backup")
    urls = voice_download.source_urls(model)
    assert urls == [
        "https://huggingface.co/org/gone/resolve/abc123/m.gguf",
        "https://huggingface.co/me/backup/resolve/main/m1/m.gguf",
    ]

    # Half the file came from the first source before it vanished.
    part = voice_download.partial_file_path(model)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data[:600])
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("Range")))
        if "/org/gone/" in request.url.path:
            return httpx.Response(404)
        rest = data[600:]
        return httpx.Response(206, content=rest, headers={"Content-Length": str(len(rest))})

    events = list(voice_download.download_model(model, transport=httpx.MockTransport(handler)))
    assert events[-1]["status"] == "done"
    assert seen == [("/org/gone/resolve/abc123/m.gguf", "bytes=600-"), ("/me/backup/resolve/main/m1/m.gguf", "bytes=600-")]
    assert voice_download.model_file_path(model).read_bytes() == data


def test_download_reports_every_failed_source(monkeypatch):
    monkeypatch.setenv("POS_VOICE_MIRRORS", "me/backup")
    model = {"id": "m2", "repo": "org/gone", "file": "m.gguf", "size_bytes": 10, "sha256": "0" * 64}
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    with pytest.raises(voice_download.DownloadError, match="every source") as exc:
        list(voice_download.download_model(model, transport=transport))
    assert str(exc.value).count("HTTP 404") == 2


@pytest.mark.skipif(not os.environ.get("POS_CHECK_VOICE_LINKS"), reason="Set POS_CHECK_VOICE_LINKS=1 to check catalog links")
def test_every_catalog_file_is_downloadable():
    """Before a release: each size's pinned URL answers with the expected size."""
    bad = []
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        for entry in voice.load_models():
            for v in entry["variants"]:
                m = voice.resolve(entry, v["quant"])
                url = voice_download.source_urls(m)[0]
                r = client.head(url)
                size = int(r.headers.get("x-linked-size") or r.headers.get("content-length") or 0)
                if r.status_code != 200 or size != v["size_bytes"]:
                    bad.append(f"{entry['id']} {v['quant']}: HTTP {r.status_code}, {size} bytes")
    assert not bad, "\n".join(bad)


def _use_small_fake_model(monkeypatch) -> None:
    """Point the selected model at a tiny installed file of the right size."""
    payload = b"fake-gguf"
    model = _fake_model(voice.default_model(), payload)
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: model)
    monkeypatch.setattr(voice, "default_model", lambda _quant=None: model)
    _install_fake_model(model, payload)


# --- review fixes ---------------------------------------------------------


def test_recordings_blocked_when_open_folder_is_config(tmp_path, monkeypatch):
    """Opening ~/.config or ~/.config/pos must not expose saved recordings
    through paths given relative to the open folder."""
    from pos import files, subagent

    config = tmp_path / "home" / ".config"
    rec = config / "pos" / "voice-recordings"
    rec.mkdir(parents=True)
    (rec / "clip.wav").write_bytes(b"RIFF")
    (config / "pos" / "notes.txt").write_text("ok")
    monkeypatch.setattr(voice_recordings, "RECORDINGS_DIR", rec)

    for root, rel in ((config, "pos/voice-recordings/clip.wav"), (config / "pos", "voice-recordings/clip.wav")):
        with pytest.raises(files.FileAccessError) as e:
            files.resolve_inside(str(root), rel)
        assert e.value.status == 403
        with pytest.raises(ValueError, match="Refused"):
            subagent._resolve_inside(root.resolve(), rel)

    # The rest of the folder stays readable, and the tree marks the folder locked.
    assert files.resolve_inside(str(config), "pos/notes.txt").name == "notes.txt"
    entries, _ = files.list_dir(str(config), "pos")
    assert {e.name: e.locked for e in entries}["voice-recordings"] is True


def test_truncated_wav_decodes_instead_of_crashing():
    wav = _make_wav(0.5, channels=2)
    pcm, _ = voice_runtime.decode_wav_to_pcm16k(wav[:-3])  # cut mid-frame
    assert len(pcm) > 0
    with pytest.raises(voice_runtime.AudioFormatError):
        voice_runtime.decode_wav_to_pcm16k(wav[:44] + b"\x01")  # header + one stray byte


def test_silent_clip_does_not_load_the_model(monkeypatch):
    fake = _FakeRuntime()
    voice_runtime.set_runtime_override(fake)
    _use_small_fake_model(monkeypatch)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 16000)
    r = TestClient(app).post("/voice/transcribe", files={"file": ("c.wav", buf.getvalue(), "audio/wav")})
    assert r.status_code == 200 and r.json()["silent"] is True
    assert fake.loaded == [] and fake.calls == []


def test_reported_time_excludes_model_load(monkeypatch):
    import time as _time

    class _SlowLoad(_FakeRuntime):
        def load(self, model_path, device="auto", need_bytes=None):
            _time.sleep(0.3)
            return super().load(model_path, device, need_bytes)

    voice_runtime.set_runtime_override(_SlowLoad())
    _use_small_fake_model(monkeypatch)
    r = TestClient(app).post("/voice/transcribe", files={"file": ("c.wav", _make_wav(0.5), "audio/wav")})
    assert r.status_code == 200
    assert r.json()["seconds"] < 0.2


def test_oversize_upload_is_refused_early():
    voice_runtime.set_runtime_override(_FakeRuntime())
    big = b"\x00" * (voice_runtime.MAX_WAV_BYTES + 1)
    r = TestClient(app).post("/voice/transcribe", content=big, headers={"Content-Type": "audio/wav"})
    assert r.status_code == 413


def test_delete_unloads_only_the_loaded_model_and_not_mid_download(monkeypatch):
    from pos import routes_voice

    rt = voice_runtime.TranscribeCppRuntime()
    rt._model = object()
    rt._loaded_path = Path("/models/a.gguf")
    assert rt.unload_if(Path("/models/b.gguf")) is False
    assert rt._model is not None
    assert rt.unload_if(Path("/models/a.gguf")) is True
    assert rt._model is None

    model = {**voice.default_model(), "quant": "Q8_0"}
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: model)
    key = f"{model['id']}:Q8_0"
    routes_voice._DOWNLOADING.add(key)
    try:
        assert TestClient(app).delete("/voice/model").status_code == 409
    finally:
        routes_voice._DOWNLOADING.discard(key)


def test_load_and_transcribe_hold_one_lock():
    """A concurrent request can't swap the model between load and transcribe."""
    import threading

    rt = voice_runtime.TranscribeCppRuntime()
    seen: list[bool] = []

    def fake_load(path, device="auto", need_bytes=None):
        with rt._lock:
            return "CPU"

    def fake_transcribe(pcm, language=None, mode="clean"):
        # Another thread must not be able to take the lock now.
        got = threading.Thread(target=lambda: seen.append(rt._lock.acquire(timeout=0.05)))
        got.start()
        got.join()
        return "ok"

    rt.load = fake_load  # type: ignore[method-assign]
    rt.transcribe = fake_transcribe  # type: ignore[method-assign]
    text, device, _ = rt.run(Path("/m.gguf"), "cpu", np.zeros(10, dtype=np.float32), None, "clean")
    assert (text, device) == ("ok", "CPU")
    assert seen == [False]


def test_cpu_percent_is_shared_between_pollers(monkeypatch):
    from pos import system

    calls = iter([10.0, 99.0])
    monkeypatch.setattr(system.psutil, "cpu_percent", lambda interval=None: next(calls))
    monkeypatch.setattr(system, "_cpu_last", None)
    assert system._cpu_percent() == 10.0
    assert system._cpu_percent() == 10.0  # a second poller within a second gets the same reading


# --- second review --------------------------------------------------------


def test_refused_second_download_does_not_hold_the_lock(monkeypatch):
    """The 'already downloading' frame is sent with the lock released, so other
    requests that take it on the event loop can't freeze the server."""
    import asyncio

    from pos import routes_voice

    model = {"id": "race-model", "repo": "o/r", "file": "m.gguf", "size_bytes": 1, "sha256": "", "quant": "Q8_0"}
    monkeypatch.setattr(voice, "get_model", lambda _id=None, _quant=None: model)

    async def scenario():
        resp = await routes_voice.download_voice_model(model_id=None, quant=None)
        routes_voice._DOWNLOADING.add("race-model:Q8_0")  # another request claimed it meanwhile
        try:
            it = resp.body_iterator.__aiter__()
            frame = await it.__anext__()
            free = routes_voice._DOWNLOADING_LOCK.acquire(blocking=False)
            if free:
                routes_voice._DOWNLOADING_LOCK.release()
            await it.aclose()
            return frame, free
        finally:
            routes_voice._DOWNLOADING.discard("race-model:Q8_0")

    frame, free = asyncio.run(scenario())
    assert "already downloading" in (frame.decode() if isinstance(frame, bytes) else frame)
    assert free


def test_auto_skips_a_gpu_too_small_for_the_model_and_falls_back_on_failure():
    from types import SimpleNamespace as NS

    rt = voice_runtime.TranscribeCppRuntime()
    gpu = NS(name="Vulkan1", description="RTX 4060", kind="vulkan", device_type="gpu",
             memory_free=1_500_000_000, memory_total=8_000_000_000)
    cpu = NS(name="CPU", description="i7", kind="cpu", device_type="cpu", memory_free=None, memory_total=None)
    loads: list[str] = []

    def model_ctor(path, *, backend="auto", device=None):  # transcribe.cpp's signature
        loads.append(backend)
        if backend == "vulkan":
            raise RuntimeError("out of device memory")
        return object()

    mod = NS(backends=lambda: [gpu, cpu], Model=model_ctor)
    # A 0.75 GB model fits in 1.5 GB free; a 5 GB one does not.
    assert rt._pick_backend(mod, "auto", 750_000_000)[1] == "RTX 4060 (Vulkan)"
    assert rt._pick_backend(mod, "auto", 5_000_000_000)[1] == "CPU"

    # Auto that picked the GPU but failed to load there runs on the CPU.
    rt._import = lambda: mod  # type: ignore[method-assign]
    assert rt.load(Path("/m.gguf"), "auto", 750_000_000) == "CPU"
    assert loads == ["vulkan", "cpu"]
    # An explicit GPU choice reports the failure instead.
    rt.unload()
    with pytest.raises(RuntimeError):
        rt.load(Path("/m.gguf"), "gpu", 750_000_000)


def test_recordings_blocked_through_a_symlinked_config(tmp_path, monkeypatch):
    from pos import sandbox

    real_cfg = tmp_path / "data" / "config"
    rec = real_cfg / "pos" / "voice-recordings"
    rec.mkdir(parents=True)
    (rec / "clip.json").write_text("{}")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".config").symlink_to(real_cfg)
    monkeypatch.setattr(voice_recordings, "RECORDINGS_DIR", home / ".config" / "pos" / "voice-recordings")

    root = str(tmp_path / "data")
    req = type("Req", (), {"tool_call": {"id": "c", "name": "read_file",
                                         "args": {"file_path": "config/pos/voice-recordings/clip.json"}}})()
    refused = guards._check(req, root=root)
    assert refused is not None and "Refused" in refused.content

    _files, dirs = sandbox._secrets(tmp_path / "data")
    assert tmp_path / "data" / "config" / "pos" / "voice-recordings" in dirs


def test_oversize_multipart_upload_is_refused_before_parsing(monkeypatch):
    """Refused before the form is parsed, so an oversize upload is never
    spooled to disk."""
    from starlette.requests import Request as StarletteRequest

    parsed: list[int] = []
    real_get_form = StarletteRequest._get_form

    async def spy(self, *a, **kw):
        parsed.append(1)
        return await real_get_form(self, *a, **kw)

    monkeypatch.setattr(StarletteRequest, "_get_form", spy)
    voice_runtime.set_runtime_override(_FakeRuntime())
    big = b"\x00" * (voice_runtime.MAX_WAV_BYTES + 200_000)
    r = TestClient(app).post("/voice/transcribe", files={"file": ("c.wav", big, "audio/wav")})
    assert r.status_code == 413
    assert parsed == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are not enforced on Windows")
def test_recordings_are_private_to_the_user(monkeypatch):
    monkeypatch.setattr(os, "umask", os.umask)  # restored by monkeypatch
    old = os.umask(0o022)
    try:
        wav = voice_recordings.save_recording(b"RIFF", {"text": "hi"})
    finally:
        os.umask(old)
    assert (wav.stat().st_mode & 0o777) == 0o600
    assert (wav.with_suffix(".json").stat().st_mode & 0o777) == 0o600
    assert (wav.parent.stat().st_mode & 0o777) == 0o700


# --- third review ---------------------------------------------------------


def test_failed_recording_save_keeps_the_transcription(monkeypatch):
    voice_runtime.set_runtime_override(_FakeRuntime(reply="kept text"))
    _use_small_fake_model(monkeypatch)

    def boom(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(voice_recordings, "save_recording", boom)
    client = TestClient(app)
    assert client.put("/voice/settings", json={"keep_recordings": True}).status_code == 200
    r = client.post("/voice/transcribe", files={"file": ("c.wav", _make_wav(0.5), "audio/wav")})
    assert r.status_code == 200
    assert r.json()["text"] == "kept text"


def test_auto_moves_back_to_the_gpu_when_it_frees_up(monkeypatch):
    from types import SimpleNamespace as NS

    rt = voice_runtime.TranscribeCppRuntime()
    gpu = NS(name="Vulkan1", description="RTX 4060", kind="vulkan", device_type="gpu",
             memory_free=500_000_000, memory_total=8_000_000_000)
    cpu = NS(name="CPU", description="i7", kind="cpu", device_type="cpu", memory_free=None, memory_total=None)
    loads: list[str] = []

    def model_ctor(path, *, backend="auto", device=None):
        loads.append(backend)
        return object()

    mod = NS(backends=lambda: [gpu, cpu], Model=model_ctor)
    rt._import = lambda: mod  # type: ignore[method-assign]
    m = Path("/m.gguf")

    assert rt.load(m, "auto", 750_000_000) == "CPU"  # an LLM holds the GPU
    assert rt.load(m, "auto", 750_000_000) == "CPU"  # still full: cached, no reload
    assert loads == ["cpu"]
    gpu.memory_free = 6_000_000_000  # the LLM unloaded
    assert rt.load(m, "auto", 750_000_000) == "RTX 4060 (Vulkan)"
    assert loads == ["cpu", "vulkan"]
    # On the GPU now, its own model makes it look fuller: it stays put.
    gpu.memory_free = 300_000_000
    assert rt.load(m, "auto", 750_000_000) == "RTX 4060 (Vulkan)"
    assert loads == ["cpu", "vulkan"]


def test_auto_waits_before_retrying_a_gpu_that_failed(monkeypatch):
    from types import SimpleNamespace as NS

    rt = voice_runtime.TranscribeCppRuntime()
    gpu = NS(name="Vulkan1", description="RTX 4060", kind="vulkan", device_type="gpu",
             memory_free=6_000_000_000, memory_total=8_000_000_000)
    cpu = NS(name="CPU", description="i7", kind="cpu", device_type="cpu", memory_free=None, memory_total=None)
    loads: list[str] = []

    def model_ctor(path, *, backend="auto", device=None):
        loads.append(backend)
        if backend == "vulkan":
            raise RuntimeError("out of device memory")
        return object()

    rt._import = lambda: NS(backends=lambda: [gpu, cpu], Model=model_ctor)  # type: ignore[method-assign]
    assert rt.load(Path("/m.gguf"), "auto") == "CPU"
    assert rt.load(Path("/m.gguf"), "auto") == "CPU"
    assert loads == ["vulkan", "cpu"]  # no second GPU attempt right away


def test_voice_runtime_survives_a_plain_uv_sync():
    import tomllib

    data = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    assert any(d.startswith("transcribe-cpp") for d in data["dependency-groups"]["voice"])
    assert "voice" in data["tool"]["uv"]["default-groups"]


def test_voice_mode_settings_defaults_and_validation():
    client = TestClient(app)
    r = client.get("/voice/settings")
    assert r.status_code == 200
    d = r.json()
    assert d["live_model"] is None
    assert d["live_quant"] is None
    assert d["speak_replies"] is True
    assert d["turn_wait"] == "normal"
    assert d["idle_minutes"] == 5
    assert d["fast_answers"] is True

    # Valid updates round-trip cleanly.
    r2 = client.put(
        "/voice/settings",
        json={
            "live_model": "moonshine-streaming-tiny",
            "live_quant": "Q8_0",
            "speak_replies": False,
            "turn_wait": "fast",
            "idle_minutes": 15,
            "fast_answers": False,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["live_model"] == "moonshine-streaming-tiny"
    assert d2["live_quant"] == "Q8_0"
    assert d2["speak_replies"] is False
    assert d2["turn_wait"] == "fast"
    assert d2["idle_minutes"] == 15
    assert d2["fast_answers"] is False

    # Bad turn_wait falls back to default "normal"; idle_minutes clamped to [1, 60].
    r3 = client.put("/voice/settings", json={"turn_wait": "instant", "idle_minutes": 0})
    assert r3.status_code == 200
    assert r3.json()["turn_wait"] == "normal"
    assert r3.json()["idle_minutes"] == 1

    r4 = client.put("/voice/settings", json={"idle_minutes": 999})
    assert r4.status_code == 200
    assert r4.json()["idle_minutes"] == 60


def test_download_safe_rel_path_symlinks_and_gated_mirrors(tmp_path, monkeypatch):
    # Path traversal and absolute paths are rejected.
    base = tmp_path / "models" / "m1"
    base.mkdir(parents=True)
    for bad in ("../evil.bin", "a/../../evil.bin", "/etc/passwd", "", "."):
        with pytest.raises(voice_download.DownloadError):
            voice_download._safe_rel_path(base, bad)

    # A symlinked top-level model directory is still allowed.
    real_dir = tmp_path / "real-model"
    real_dir.mkdir()
    link_dir = tmp_path / "models" / "linked"
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")
    resolved = voice_download._safe_rel_path(link_dir, "weights.bin")
    assert resolved == link_dir / "weights.bin"

    # A symlinked file inside the model directory is rejected on download and skipped on delete.
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"keep-me")
    (real_dir / "weights.bin.partial").symlink_to(outside)
    m = {"id": "linked", "repo": "org/m", "file": "weights.bin", "size_bytes": 10, "sha256": "", "_dir": str(link_dir)}
    with pytest.raises(voice_download.DownloadError, match="symlink"):
        list(voice_download.download_model(m, transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"0" * 10))))
    assert voice_download.delete_model(m) is False
    assert outside.read_bytes() == b"keep-me"

    # Gated models skip mirrors in source_urls() and _sub_jobs() only marks own-repo files gated.
    monkeypatch.setenv("POS_VOICE_MIRRORS", "user/mirror")
    gated_model = {
        "id": "g1",
        "repo": "org/gated",
        "gated": True,
        "file": "m.gguf",
        "files": [
            {"path": "m.gguf", "size_bytes": 10},
            {"path": "other.bin", "size_bytes": 10, "repo": "org/public"},
            {"path": "ext.bin", "size_bytes": 10, "url": "https://example.com/ext.bin"},
        ],
    }
    assert len(voice_download.source_urls(gated_model)) == 1
    jobs = voice_download._sub_jobs(gated_model)
    assert [j["gated"] for j in jobs] == [True, False, False]


def test_tinyasr_top_k_and_sanitize():
    from pos.voice import tinyasr_backend as tb

    arr = np.array([0.1, 0.9, 0.3, 0.8, 0.2, 0.7], dtype=np.float32)
    assert list(tb._top_k(arr, 3)) == list(np.argsort(-arr)[:3])
    assert list(tb._top_k(arr, 10)) == list(np.argsort(-arr))
