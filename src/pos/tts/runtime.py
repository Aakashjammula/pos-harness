"""Text-to-speech engines behind one interface.

`stream(model, text, voice, speed)` yields float32 mono chunks at the model's
`sample_rate`, one or more per sentence, so playback can start after the first
sentence and a cancel takes effect between sentences.

Engines (each an optional package, in the `tts` dependency group):
- neutts: NeuTTS Mini 1 (GGUF on CPU; streams inside a sentence too).
- kokoro_onnx: Kokoro 82M through ONNX Runtime (espeak bundled).
- ptts: Phonon (Rust; streams inside a sentence too).
- supertonic: Supertonic 3 through ONNX Runtime.
Every engine is given local files pos downloaded; none downloads on its own.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pos import tts
from pos.lazy import IdleUnload, np
from pos.tts import download as tts_download
from pos.tts import text as tts_text
from pos.voice.runtime import idle_seconds


def _installed(module: str) -> bool:
    """Whether a package is installed, without importing it (ONNX Runtime is heavy)."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


class TtsUnavailableError(RuntimeError):
    """The engine's package is not installed, or the model isn't downloaded."""


class TtsEngine(ABC):
    id: str = "base"

    def __init__(self) -> None:
        # One synthesis at a time per engine; loading and speaking happen
        # under the same lock so another request can't swap the model mid-way.
        self.lock = threading.RLock()
        self._loaded: tuple[str, str] | None = None  # (model id, quant)
        self._idle = IdleUnload(self.lock, self.unload, idle_seconds)

    @abstractmethod
    def available(self) -> bool:
        """Whether the engine's Python package is installed."""

    @abstractmethod
    def _load(self, model: dict[str, Any], folder: Path) -> None: ...

    @abstractmethod
    def _speak(self, model: dict[str, Any], piece: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        """Audio for one sentence."""

    def voices(self, model: dict[str, Any]) -> list[dict[str, Any]]:
        return list(model.get("voices") or [])

    def load(self, model: dict[str, Any]) -> None:
        key = (model["id"], model["quant"])
        with self.lock:
            if self._loaded == key:
                self._idle.used()
                return
            if not self.available():
                raise TtsUnavailableError("Read aloud isn't installed. Run: uv sync --group tts")
            if not tts_download.is_installed(model):
                raise TtsUnavailableError(f"{model['label']} isn't downloaded yet. Download it in Settings → Voice.")
            self.unload()
            self._load(model, tts.model_dir(model))
            self._loaded = key
            self._idle.used()

    def unload(self) -> None:
        with self.lock:
            self._loaded = None

    def stream(
        self,
        model: dict[str, Any],
        pieces: list[str],
        voice: str | None,
        speed: float = 1.0,
        cancel: threading.Event | None = None,
    ) -> Iterator[np.ndarray]:
        """Speaks `pieces` (sentences of speakable text) in order."""
        voice = voice or model.get("default_voice") or ""
        with self.lock:
            self.load(model)
            try:
                for piece in pieces:
                    if cancel is not None and cancel.is_set():
                        return
                    for chunk in self._speak(model, piece, voice, speed):
                        if cancel is not None and cancel.is_set():
                            return
                        yield np.asarray(chunk, dtype=np.float32).reshape(-1)
            finally:
                self._idle.used()


# Kokoro voice ids start with a language letter: a/b = US/UK English, e =
# Spanish, f = French, h = Hindi, i = Italian, j = Japanese, p = Portuguese,
# z = Mandarin.
_KOKORO_LANG = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "j": "ja", "p": "pt-br", "z": "cmn"}


class KokoroEngine(TtsEngine):
    id = "kokoro_onnx"

    def __init__(self) -> None:
        super().__init__()
        self._kokoro: Any = None

    def available(self) -> bool:
        return _installed("kokoro_onnx")

    def _files(self, model: dict[str, Any], folder: Path) -> tuple[Path, Path]:
        onnx = next(f for f in model["files"] if f["path"].endswith(".onnx"))
        voices = next(f for f in model["files"] if f["path"].endswith(".bin"))
        return folder / onnx["path"], folder / voices["path"]

    def _load(self, model: dict[str, Any], folder: Path) -> None:
        from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

        onnx, voices = self._files(model, folder)
        self._kokoro = Kokoro(str(onnx), str(voices))

    def unload(self) -> None:
        with self.lock:
            self._kokoro = None
            super().unload()

    def voices(self, model: dict[str, Any]) -> list[dict[str, Any]]:
        """Read from the downloaded voices file (an .npz), without loading the model."""
        _onnx, path = self._files(model, tts.model_dir(model))
        try:
            with np.load(path) as npz:
                names = sorted(npz.files)
        except (OSError, ValueError):
            return []
        return [{"id": n, "label": n, "locale": _KOKORO_LANG.get(n[:1], "")} for n in names]

    def _speak(self, model: dict[str, Any], piece: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        lang = _KOKORO_LANG.get(voice[:1], "en-us")
        audio, _sr = self._kokoro.create(piece, voice=voice, speed=speed, lang=lang)
        yield audio


class PhononEngine(TtsEngine):
    id = "ptts"

    def __init__(self) -> None:
        super().__init__()
        self._tts: Any = None
        self._voices: set[str] = set()

    def available(self) -> bool:
        return _installed("ptts")

    def _load(self, model: dict[str, Any], folder: Path) -> None:
        import ptts  # type: ignore[import-not-found]

        # Local files only: never let the engine reach the network.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        quant = {"Q8": "q8", "Q4K": "q4k"}.get(model["quant"], None)
        try:
            self._tts = ptts.TTS(str(folder), quant=quant, lang="en")
        except Exception:
            if quant is None:
                raise
            self._tts = ptts.TTS(str(folder), lang="en")
        self._voices = set()
        default = folder / "default-voice.safetensors"
        if default.is_file():
            self._tts.add_voice("default", str(default))
            self._voices.add("default")

    def unload(self) -> None:
        with self.lock:
            self._tts = None
            self._voices = set()
            super().unload()

    def _speak(self, model: dict[str, Any], piece: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        if voice not in self._voices:
            path = tts_download.ensure_voice(model, voice)
            if path is None:
                voice = "default"
            else:
                self._tts.add_voice(voice, str(path))
                self._voices.add(voice)
        # Phonon has no speed control (the catalog says so; the UI hides it).
        yield from self._tts.stream(piece, voice=voice)


class SupertonicEngine(TtsEngine):
    id = "supertonic"

    def __init__(self) -> None:
        super().__init__()
        self._tts: Any = None
        self._styles: dict[str, Any] = {}

    def available(self) -> bool:
        return _installed("supertonic")

    def _load(self, model: dict[str, Any], folder: Path) -> None:
        from supertonic import TTS  # type: ignore[import-not-found]

        self._tts = TTS(model="supertonic-3", model_dir=str(folder), auto_download=False)
        self._styles = {}

    def unload(self) -> None:
        with self.lock:
            self._tts = None
            self._styles = {}
            super().unload()

    def _speak(self, model: dict[str, Any], piece: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        style = self._styles.get(voice)
        if style is None:
            style = self._styles[voice] = self._tts.get_voice_style(voice_name=voice)
        lang = model.get("_lang") or "en"
        if lang not in model.get("languages", []):
            lang = "en"
        wav, _duration = self._tts.synthesize(piece, voice_style=style, speed=1.05 * speed, lang=lang)
        yield wav


class NeuTtsEngine(TtsEngine):
    id = "neutts"

    def __init__(self) -> None:
        super().__init__()
        self._tts: Any = None

    def available(self) -> bool:
        return _installed("neutts")

    def _load(self, model: dict[str, Any], folder: Path) -> None:
        os.environ.setdefault("NEUTTS_TELEMETRY", "0")
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from neutts import NeuTTSMini  # type: ignore[import-not-found]

        self._tts = NeuTTSMini(str(folder), telemetry=False)
        warmup = getattr(self._tts, "warmup", None)
        if callable(warmup):
            try:
                warmup()
            except Exception:
                pass

    def unload(self) -> None:
        with self.lock:
            if self._tts is not None:
                try:
                    self._tts.close()
                except Exception:
                    pass
                self._tts = None
            super().unload()

    def _speak(self, model: dict[str, Any], piece: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        lang = model.get("_lang") or "en"
        if lang not in model.get("languages", []):
            lang = "en"
        speaker = voice or model.get("default_voice") or "arthur"
        speakers = getattr(self._tts, "SPEAKERS", None)
        if speakers is not None and speaker not in speakers:
            speaker = model.get("default_voice") or "arthur"
        yield from self._tts.infer_stream(piece, speaker=speaker, language=lang)


_ENGINES: dict[str, TtsEngine] = {}
_ENGINES_LOCK = threading.Lock()
_OVERRIDE: TtsEngine | None = None


def set_engine_override(engine: TtsEngine | None) -> None:
    """Tests: use `engine` for every model."""
    global _OVERRIDE
    _OVERRIDE = engine


def get_engine(engine_id: str) -> TtsEngine:
    if _OVERRIDE is not None:
        return _OVERRIDE
    with _ENGINES_LOCK:
        if engine_id not in _ENGINES:
            cls = {
                "neutts": NeuTtsEngine,
                "kokoro_onnx": KokoroEngine,
                "ptts": PhononEngine,
                "supertonic": SupertonicEngine,
            }.get(engine_id)
            if cls is None:
                raise TtsUnavailableError(f"Unknown TTS engine {engine_id!r}.")
            _ENGINES[engine_id] = cls()
        return _ENGINES[engine_id]


def unload_others(keep: str) -> None:
    """Frees the models of other engines when one starts, to save memory."""
    with _ENGINES_LOCK:
        others = [e for k, e in _ENGINES.items() if k != keep]
    for e in others:
        if e.lock.acquire(blocking=False):
            try:
                e.unload()
            finally:
                e.lock.release()


def to_pcm16(chunk: np.ndarray) -> bytes:
    return (np.clip(chunk, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def speak(model: dict[str, Any], markdown: str, voice: str | None, speed: float,
          cancel: threading.Event | None = None) -> Iterator[np.ndarray]:
    """Reads a chat message aloud with `model`."""
    pieces = tts_text.pieces(tts_text.speakable(markdown))
    engine = get_engine(model["engine"])
    unload_others(model["engine"])
    yield from engine.stream(model, pieces, voice, speed, cancel)


def warmup_selected() -> None:
    """Best-effort preload of the currently selected TTS model (for Voice Mode start)."""
    from pos.tts import settings as tts_settings

    cfg = tts_settings.load()
    model = tts.get_model(cfg.get("model"), cfg.get("quant")) or tts.default_model(cfg.get("quant"))
    engine = get_engine(model["engine"])
    if not engine.available() or not tts_download.is_installed(model):
        return
    unload_others(model["engine"])
    engine.load(model)
