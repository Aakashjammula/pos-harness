"""What an idle server keeps in memory: no unused SDKs, no unused speech model."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from pos.lazy import IdleUnload
from pos.tts import runtime as tts_runtime
from pos.voice import runtime as voice_runtime
from pos.voice.live import stt


def _python(code: str) -> str:
    """Runs `code` in a fresh interpreter: what is imported depends on it."""
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


def test_the_app_starts_without_unused_packages():
    heavy = "('numpy', 'anthropic', 'google.genai', 'langchain_anthropic', 'langchain_google_genai', 'onnxruntime', 'pandas')"
    assert _python(f"import sys, pos.app; print([m for m in {heavy} if m in sys.modules])") == "[]"


def test_deepagents_still_knows_claude_and_gemini_models():
    out = _python("""
        import pos.agent
        from deepagents.middleware import filesystem, memory
        from deepagents.middleware._prompt_caching import AnthropicPromptCachingMiddleware
        print(isinstance(object(), memory.ChatAnthropic))
        from langchain_anthropic import ChatAnthropic
        from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware as Real
        from langchain_google_genai import ChatGoogleGenerativeAI
        claude = ChatAnthropic(model="claude-sonnet-4-5", api_key="x")
        gemini = ChatGoogleGenerativeAI(model="gemini-2.5-pro", google_api_key="x")
        print(isinstance(claude, memory.ChatAnthropic), isinstance(gemini, memory.ChatAnthropic))
        print(isinstance(claude, filesystem._GOOGLE_FILE_MODEL_TYPES), isinstance(gemini, filesystem._GOOGLE_FILE_MODEL_TYPES))
        print(type(AnthropicPromptCachingMiddleware()) is Real)
    """)
    assert out.split() == ["False", "True", "False", "False", "True", "True"]


def test_a_deepagents_needing_more_gets_the_real_packages(tmp_path: Path):
    (tmp_path / "deepagents.py").write_text(
        "from langchain_anthropic import ChatAnthropic\n"
        "from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware\n"
        "class Mine(AnthropicPromptCachingMiddleware): pass\n", encoding="utf-8")
    assert _python(f"""
        import sys
        sys.path.insert(0, {str(tmp_path)!r})
        from pos import lazy
        lazy.import_deepagents()
        import deepagents, langchain_anthropic
        print(deepagents.ChatAnthropic is langchain_anthropic.ChatAnthropic)
    """) == "True"


@pytest.mark.parametrize(("configured", "loaded"), [([], []), (["anthropic"], ["langchain_anthropic"])])
def test_a_configured_providers_sdk_is_loaded_in_the_background(monkeypatch: pytest.MonkeyPatch, configured, loaded):
    from pos import app as app_mod
    from pos import providers

    entries = [providers.ProviderConfig(id=p, name=p, protocol=p, api_key="k") for p in configured]
    entries.append(providers.ProviderConfig(id="g", name="g", protocol="google_genai", api_key="k", enabled=False))
    imported: list[str] = []
    monkeypatch.setattr(providers, "load_all", lambda: entries)
    monkeypatch.setattr(app_mod.importlib, "import_module", imported.append)
    app_mod._load_provider_sdks()
    assert imported == loaded


# -- speech models --------------------------------------------------------------


def _until(check, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def _stt(monkeypatch: pytest.MonkeyPatch, seconds: str) -> tuple[voice_runtime.TranscribeCppRuntime, list[str]]:
    monkeypatch.setenv("POS_SPEECH_IDLE_SECONDS", seconds)
    loads: list[str] = []

    class Stream:
        def feed(self, _pcm): ...
        def finalize(self): ...
        def text(self): return "hi"

    class Session:
        def __enter__(self): return self
        def __exit__(self, *_exc): ...
        def run(self, _pcm): return "hi"
        def stream(self, **_kwargs): return Stream()

    class Model:
        def __init__(self, path): loads.append(path)
        def session(self): return Session()

    rt = voice_runtime.TranscribeCppRuntime()
    mod = type("Mod", (), {"backends": staticmethod(lambda: []), "Model": Model})
    monkeypatch.setattr(rt, "_import", lambda: mod)
    return rt, loads


def _clip(rt: voice_runtime.TranscribeCppRuntime) -> str:
    return rt.run(Path("m.gguf"), "cpu", np.zeros(160, dtype=np.float32), None, "clean")[0]


def test_an_unused_speech_model_is_unloaded_and_loads_again(monkeypatch: pytest.MonkeyPatch):
    rt, loads = _stt(monkeypatch, "0.1")
    assert _clip(rt) == "hi"
    assert rt._model is not None
    assert _until(lambda: rt._model is None)
    assert _clip(rt) == "hi"
    assert len(loads) == 2


def test_zero_keeps_the_speech_model(monkeypatch: pytest.MonkeyPatch):
    rt, _ = _stt(monkeypatch, "0")
    _clip(rt)
    assert rt._idle._timer is None and rt._model is not None


def test_an_open_stream_keeps_its_model(monkeypatch: pytest.MonkeyPatch):
    rt, loads = _stt(monkeypatch, "0.05")
    monkeypatch.setattr(voice_runtime, "_override", rt)
    adapter = stt.make_adapter({"id": "m", "file": "m.gguf", "_dir": ".", "streaming": True}, {"device": "cpu"})
    adapter.feed(np.zeros(160, dtype=np.float32))
    time.sleep(0.3)
    assert rt._model is not None and len(loads) == 1
    assert adapter.finish_turn() == "hi"
    assert _until(lambda: rt._model is None)
    adapter.close()


def test_each_use_starts_the_wait_again():
    unloaded: list[float] = []
    idle = IdleUnload(threading.RLock(), lambda: unloaded.append(time.monotonic()), lambda: 0.3)
    idle.used()
    time.sleep(0.2)
    idle.used()
    last = time.monotonic()
    assert _until(lambda: bool(unloaded))
    assert unloaded[0] - last >= 0.25


def test_an_unused_read_aloud_model_is_unloaded(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("POS_SPEECH_IDLE_SECONDS", "0.1")
    monkeypatch.setattr(tts_runtime.tts_download, "is_installed", lambda _m: True)
    monkeypatch.setattr(tts_runtime.tts, "model_dir", lambda _m: Path("."))

    class Engine(tts_runtime.TtsEngine):
        def available(self): return True
        def _load(self, model, folder): ...
        def _speak(self, model, piece, voice, speed): yield np.zeros(4)

    engine = Engine()
    assert len(list(engine.stream({"id": "a", "quant": "Q"}, ["one", "two"], None))) == 2
    assert engine._loaded == ("a", "Q")
    assert _until(lambda: engine._loaded is None)
