"""Read aloud (local TTS): catalog, text cleanup, downloads, settings, socket."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pos import hf_auth, tts
from pos.app import app
from pos.tts import download as tts_download
from pos.tts import runtime as tts_runtime
from pos.tts import settings as tts_settings
from pos.tts import text as tts_text


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tts, "MODELS_DIR", tmp_path / "tts")
    monkeypatch.setattr(tts_settings, "SETTINGS_PATH", tmp_path / "tts.json")
    monkeypatch.setattr(hf_auth, "TOKEN_PATH", tmp_path / "hf-token")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-home"))
    tts_runtime.set_engine_override(None)
    yield
    tts_runtime.set_engine_override(None)


def _client() -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1")


# --- catalog --------------------------------------------------------------


def test_catalog_entries_are_complete():
    models = tts.load_models()
    assert [m["id"] for m in models] == ["neutts-mini-1", "kokoro-82m", "phonon-40m-en", "supertonic-3"]
    for m in models:
        for key in ("label", "engine", "repo", "languages", "license", "default_quant", "default_voice",
                    "sample_rate", "variants", "shared_files", "notes"):
            assert m.get(key) not in (None, "", []), (m["id"], key)
        assert m["default_quant"] in {v["quant"] for v in m["variants"]}
        files = [f for v in m["variants"] for f in v["files"]] + m["shared_files"]
        for f in files:
            assert f["size_bytes"] > 0
            # Only Phonon's two small gated config files have no published hash.
            if not (m["id"] == "phonon-40m-en" and f["path"] in ("config.json", "tokenizer.json")):
                assert len(f["sha256"]) == 64, (m["id"], f["path"])
            if f.get("url"):
                assert f["url"].startswith("https://github.com/thewh1teagle/kokoro-onnx/releases/download/")
        if m["voices"]:
            assert m["default_voice"] in {v["id"] for v in m["voices"]}
    phonon = tts._find("phonon-40m-en")
    assert phonon["gated"] and phonon["license_custom"] and not phonon["speed_control"]
    assert all(v["file"]["repo"] == "gradium/phonon-voices" for v in phonon["voices"])


def test_resolve_picks_a_size_and_adds_shared_files():
    k = tts.get_model("kokoro-82m", "fp16")
    assert k["quant"] == "FP16"
    assert [f["path"] for f in k["files"]] == ["kokoro-v1.0.fp16.onnx", "voices-v1.0.bin"]
    assert k["size_bytes"] == sum(f["size_bytes"] for f in k["files"])
    assert tts.get_model("kokoro-82m", "nope")["quant"] == "INT8"
    assert tts.get_model("missing") is None
    assert tts.default_model()["id"] == "neutts-mini-1"
    neutts = tts._find("neutts-mini-1")
    assert neutts["recommended"] and neutts["gated"] and neutts["streaming"] and not neutts["speed_control"]


# --- text -----------------------------------------------------------------


def test_speakable_drops_code_links_and_marks():
    md = (
        "## Done\nI changed **two** files, see [the docs](https://x.y/z) or https://e.com/a.\n\n"
        "```python\nprint('secret code')\n```\n\n- First\n- Second with `foo()`\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n![chart](c.png)\n"
    )
    out = tts_text.speakable(md)
    assert out == "Done. I changed two files, see the docs or link. First. Second with foo()."
    assert "secret" not in out and "|" not in out and "chart" not in out


def test_pieces_split_sentences_and_long_ones():
    assert tts_text.pieces("Hi there. Version 2.5 works! Next?") == ["Hi there.", "Version 2.5 works!", "Next?"]
    long = ", ".join(["word " * 8] * 8) + "."
    parts = tts_text.pieces(long)
    assert len(parts) > 1 and all(len(p) <= tts_text.MAX_PIECE + 1 for p in parts)


def test_sentence_buffer_for_live_reading():
    buf = tts_text.SentenceBuffer()
    assert buf.push("Hello th") == []
    assert buf.push("ere. How are") == ["Hello there."]
    assert buf.push(" you? Fine") == ["How are you?"]
    assert buf.flush() == ["Fine"]


# --- downloads ------------------------------------------------------------


def _tiny_catalog(monkeypatch, *, gated: bool = False) -> dict[str, Any]:
    weights = b"w" * 300
    weights_small = b"s" * 100
    shared = b"c" * 50
    voice = b"v" * 20

    def f(path, data, **extra):
        return {"path": path, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), **extra}

    entry = {
        "id": "tiny", "label": "Tiny", "engine": "ptts", "repo": "org/tiny", "revision": "abc",
        "languages": ["en"], "license": "MIT", "license_custom": False, "gated": gated, "streaming": True,
        "speed_control": True, "notes": "n", "default_quant": "Q8", "default_voice": "Ava", "sample_rate": 24000,
        "variants": [{"quant": "Q8", "files": [f("model.q8.gguf", weights)]},
                     {"quant": "Q4", "files": [f("model.q4.gguf", weights_small)]}],
        "shared_files": [f("onnx/config.json", shared)],
        "voices": [{"id": "Ava", "label": "Ava", "file": {**f("voices/ava.safetensors", voice),
                                                            "repo": "org/voices", "revision": "v1"}}],
    }
    monkeypatch.setattr(tts, "load_models", lambda: [entry])
    blobs = {"/org/tiny/resolve/abc/model.q8.gguf": weights, "/org/tiny/resolve/abc/model.q4.gguf": weights_small,
             "/org/tiny/resolve/abc/onnx/config.json": shared, "/org/voices/resolve/v1/voices/ava.safetensors": voice}
    return {"entry": entry, "blobs": blobs}


def _transport(blobs: dict[str, bytes], seen: list | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.url.path, request.headers.get("Authorization")))
        data = blobs.get(request.url.path)
        if data is None:
            return httpx.Response(404)
        return httpx.Response(200, content=data, headers={"Content-Length": str(len(data))})

    return httpx.MockTransport(handler)


def test_download_all_files_then_delete_keeps_shared_for_other_size(monkeypatch):
    cat = _tiny_catalog(monkeypatch)
    q8, q4 = tts.get_model("tiny", "Q8"), tts.get_model("tiny", "Q4")
    for m in (q8, q4):
        events = list(tts_download.download_model(m, transport=_transport(cat["blobs"])))
        assert events[-1]["status"] == "done" and events[-1]["total_bytes"] == m["size_bytes"]
        assert tts_download.is_installed(m)
    assert tts_download.installed_quants(cat["entry"]) == ["Q8", "Q4"]
    assert (tts.MODELS_DIR / "tiny" / "onnx" / "config.json").is_file()

    tts_download.delete_model(q8)
    assert not tts_download.is_installed(q8) and tts_download.is_installed(q4)  # shared file kept
    tts_download.delete_model(q4)
    assert not (tts.MODELS_DIR / "tiny").exists()


def test_gated_download_sends_token_only_to_the_model_repo(monkeypatch):
    cat = _tiny_catalog(monkeypatch, gated=True)
    monkeypatch.setenv("HF_TOKEN", "hf_x")
    seen: list = []
    m = tts.get_model("tiny")
    list(tts_download.download_model(m, transport=_transport(cat["blobs"], seen)))
    assert seen and all(auth == "Bearer hf_x" for _p, auth in seen)

    seen.clear()
    path = tts_download.ensure_voice(m, "Ava", transport=_transport(cat["blobs"], seen))
    assert path is not None and path.read_bytes() == cat["blobs"]["/org/voices/resolve/v1/voices/ava.safetensors"]
    assert seen == [("/org/voices/resolve/v1/voices/ava.safetensors", None)]  # other repo: no token
    assert tts_download.ensure_voice(m, "not-a-catalog-voice") is None


# --- settings and routes --------------------------------------------------


def test_settings_validation_and_speed_clamp():
    c = _client()
    assert c.get("/tts/settings").json() == {"model": None, "quant": None, "voice": None, "speed": 1.0, "language": "en"}
    r = c.put("/tts/settings", json={"model": "phonon-40m-en", "speed": 9})
    assert r.status_code == 200 and r.json()["speed"] == tts_settings.SPEED_RANGE[1]
    assert c.put("/tts/settings", json={"model": "nope"}).status_code == 400


def test_models_and_status_routes():
    c = _client()
    models = c.get("/tts/models").json()
    assert [m["id"] for m in models] == ["neutts-mini-1", "kokoro-82m", "phonon-40m-en", "supertonic-3"]
    assert models[0]["recommended"] is True
    assert all(not v["installed"] for m in models for v in m["variants"])
    st = c.get("/tts/status").json()
    assert st["model"]["id"] == "neutts-mini-1" and st["model"]["ready"] is False
    voices = c.get("/tts/voices", params={"model_id": "phonon-40m-en"}).json()
    assert "Easton" in {v["id"] for v in voices["voices"]} and "file" not in voices["voices"][0]


def test_tts_routes_require_auth():
    stranger = _client()
    stranger.cookies.clear()
    assert stranger.get("/tts/status").status_code == 401
    assert stranger.put("/tts/settings", json={"speed": 1}).status_code == 401
    assert stranger.delete("/tts/model").status_code == 401


# --- the socket -----------------------------------------------------------


class _FakeEngine(tts_runtime.TtsEngine):
    id = "fake"

    def __init__(self, delay: threading.Event | None = None) -> None:
        super().__init__()
        self.spoken: list[str] = []
        self.delay = delay

    def available(self) -> bool:
        return True

    def load(self, model):  # no files needed
        pass

    def _load(self, model, folder):
        pass

    def _speak(self, model, piece, voice, speed):
        self.spoken.append(piece)
        if self.delay is not None:
            self.delay.wait(2)
        yield np.full(240, 0.5, dtype=np.float32)


def test_socket_streams_pcm_for_a_message():
    fake = _FakeEngine()
    tts_runtime.set_engine_override(fake)
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start", "voice": "af_heart"})
        ws.send_json({"type": "text", "text": "First sentence. Second **one**.\n\n```\ncode\n```"})
        ws.send_json({"type": "end"})
        meta = ws.receive_json()
        assert meta == {"type": "meta", "sample_rate": 24000, "model": "neutts-mini-1", "voice": "af_heart"}
        frames = [ws.receive_bytes(), ws.receive_bytes()]
        assert ws.receive_json() == {"type": "done"}
    assert fake.spoken == ["First sentence.", "Second one."]
    pcm = np.frombuffer(frames[0], dtype="<i2")
    assert len(pcm) == 240 and pcm[0] == int(0.5 * 32767)


def test_socket_cancel_stops_synthesis():
    gate = threading.Event()
    fake = _FakeEngine(delay=gate)
    tts_runtime.set_engine_override(fake)
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start"})
        ws.send_json({"type": "text", "text": "One. Two. Three. Four."})
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "meta"
        ws.send_json({"type": "cancel"})
        gate.set()
        with pytest.raises(WebSocketDisconnect):
            while True:
                ws.receive_bytes()
    assert len(fake.spoken) < 4


def test_socket_reports_engine_errors():
    class Broken(_FakeEngine):
        def _speak(self, model, piece, voice, speed):
            raise RuntimeError("model file is corrupt")
            yield  # pragma: no cover

    tts_runtime.set_engine_override(Broken())
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start"})
        ws.send_json({"type": "text", "text": "Hello."})
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "meta"
        assert ws.receive_json() == {"type": "error", "error": "model file is corrupt"}


def test_socket_refuses_strangers_and_other_sites():
    tts_runtime.set_engine_override(_FakeEngine())
    stranger = _client()
    stranger.cookies.clear()
    with pytest.raises(WebSocketDisconnect) as e:
        with stranger.websocket_connect("/tts/stream") as ws:
            ws.receive_json()
    assert e.value.code == 4401

    with pytest.raises(WebSocketDisconnect) as e:
        with _client().websocket_connect("/tts/stream", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert e.value.code == 4401


def test_unavailable_model_gives_a_clear_error():
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start"})
        ws.send_json({"type": "text", "text": "Hello."})
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "meta"
        err = ws.receive_json()
        assert err["type"] == "error" and "isn't downloaded yet" in err["error"]


def test_catalog_json_is_valid_for_frontend():
    raw = json.loads((Path(tts.__file__).with_name("models.json")).read_text())
    assert isinstance(raw, list) and len(raw) == 4


def test_neutts_falls_back_when_voice_is_stale():
    seen: list[tuple[str, str | None, str | None]] = []

    class FakeNeuTts:
        SPEAKERS = {"arthur", "dave", "jo"}

        def infer_stream(self, piece: str, speaker: str | None = None, language: str | None = None):
            seen.append((piece, speaker, language))
            yield np.zeros(8, dtype=np.float32)

    engine = tts_runtime.NeuTtsEngine()
    engine._tts = FakeNeuTts()
    model = {"default_voice": "arthur", "languages": ["en"]}

    # Stale Kokoro/Phonon voice ids fall back to model default ("arthur").
    list(engine._speak(model, "Hi.", "af_heart", 1.0))
    list(engine._speak({"languages": ["en"]}, "Hi again.", "Easton", 1.0))
    # Valid NeuTTS speaker is preserved.
    list(engine._speak(model, "Valid.", "dave", 1.0))

    assert seen == [
        ("Hi.", "arthur", "en"),
        ("Hi again.", "arthur", "en"),
        ("Valid.", "dave", "en"),
    ]


def test_socket_overlong_text_returns_error_without_deadlock():
    from pos import routes_tts

    tts_runtime.set_engine_override(_FakeEngine())
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "meta"
        ws.send_json({"type": "text", "text": "a" * (routes_tts.MAX_TEXT_CHARS + 1)})
        err = ws.receive_json()
        assert err == {"type": "error", "error": "That message is too long to read aloud."}


def test_socket_validates_and_clamps_speed():
    speeds: list[float] = []

    class RecordingEngine(_FakeEngine):
        def _speak(self, model, piece, voice, speed):
            speeds.append(speed)
            yield np.full(16, 0.1, dtype=np.float32)

    tts_runtime.set_engine_override(RecordingEngine())
    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start", "speed": 99.0})
        assert ws.receive_json()["type"] == "meta"
        ws.send_json({"type": "text", "text": "Hi."})
        ws.send_json({"type": "end"})
        ws.receive_bytes()
        assert ws.receive_json() == {"type": "done"}
    assert speeds == [tts_settings.SPEED_RANGE[1]]

    with _client().websocket_connect("/tts/stream") as ws:
        ws.send_json({"type": "start", "speed": "nan"})
        err = ws.receive_json()
        assert err["type"] == "error"


def test_socket_rejects_cross_site_sec_fetch_site():
    tts_runtime.set_engine_override(_FakeEngine())
    with pytest.raises(WebSocketDisconnect) as e:
        with _client().websocket_connect("/tts/stream", headers={"sec-fetch-site": "cross-site"}) as ws:
            ws.receive_json()
    assert e.value.code == 4401


def test_tts_engine_load_fast_path_and_idle_timer(monkeypatch):
    avail_calls = 0
    installed_calls = 0
    idle_calls = 0

    class CountingEngine(tts_runtime.TtsEngine):
        id = "counting"

        def available(self) -> bool:
            nonlocal avail_calls
            avail_calls += 1
            return True

        def _load(self, model, folder) -> None:
            pass

        def _speak(self, model, piece, voice, speed):
            yield np.zeros(8, dtype=np.float32)

    def _spy_installed(_m):
        nonlocal installed_calls
        installed_calls += 1
        return True

    monkeypatch.setattr(tts_download, "is_installed", _spy_installed)
    eng = CountingEngine()

    def _spy_used():
        nonlocal idle_calls
        idle_calls += 1

    monkeypatch.setattr(eng._idle, "used", _spy_used)
    model = tts.default_model()

    eng.load(model)
    eng.load(model)  # fast-path: no extra available() / is_installed() calls
    assert avail_calls == 1
    assert installed_calls == 1
    assert idle_calls == 2
