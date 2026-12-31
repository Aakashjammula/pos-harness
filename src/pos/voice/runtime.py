"""STT Runtime interface and transcribe.cpp implementation."""

from __future__ import annotations

import inspect
import io
import os
import threading
import time
import wave
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from pos.lazy import IdleUnload, np

SAMPLE_RATE = 16000
MAX_DURATION_SECONDS = 125.0  # ~2 min cap
MAX_WAV_BYTES = 10 * 1024 * 1024  # 10 MB cap (~5 min @ 16kHz 16-bit mono)
# Cohere Transcribe 2 Nano handles up to ~35 s comfortably in a single window;
# longer clips are split near quiet points around ~30 s.


def idle_seconds() -> float:
    """How long an unused speech model stays in memory, for listening and
    reading aloud. POS_SPEECH_IDLE_SECONDS changes it; 0 keeps models loaded."""
    try:
        return float(os.environ.get("POS_SPEECH_IDLE_SECONDS", "").strip() or 600)
    except ValueError:
        return 600.0


class RuntimeUnavailableError(RuntimeError):
    """Raised when the optional voice runtime extra is not installed."""


class DeviceUnavailableError(RuntimeError):
    """Raised when the user requested GPU but no GPU backend is available."""


class AudioFormatError(ValueError):
    """Raised when the uploaded audio clip is invalid or exceeds caps."""


# A clip whose loudest 50 ms stays below this level (RMS of float PCM,
# -46 dBFS) has no speech in it: speech models invent a sentence for such
# input. The loudest moment is used, not the whole-clip average, so a quiet
# mic or a long pause before speaking still counts as speech.
SILENCE_PEAK_RMS = 0.005
_WINDOW = 800  # 50 ms at 16 kHz


def peak_level(pcm: np.ndarray) -> float:
    """RMS of the loudest 50 ms window."""
    if pcm.size == 0:
        return 0.0
    n = pcm.size // _WINDOW
    if n == 0:
        return float(np.sqrt(np.mean(np.square(pcm, dtype=np.float64))))
    frames = pcm[: n * _WINDOW].astype(np.float64).reshape(n, _WINDOW)
    return float(np.sqrt(np.mean(frames * frames, axis=1)).max())


def is_silent(pcm: np.ndarray) -> bool:
    """Whether a clip has no speech-level sound at all."""
    return peak_level(pcm) < SILENCE_PEAK_RMS


def level_db(rms: float) -> float:
    return round(20 * float(np.log10(max(rms, 1e-9))), 1)


def decode_wav_to_pcm16k(wav_bytes: bytes) -> tuple[np.ndarray, float]:
    """Decodes a PCM WAV clip to 1D float32 [-1, 1] at 16 kHz mono.

    Returns:
        (pcm16k, duration_seconds)
    """
    if not wav_bytes:
        raise AudioFormatError("Audio clip is empty.")
    if len(wav_bytes) > MAX_WAV_BYTES:
        raise AudioFormatError(f"Audio clip is too large (max {MAX_WAV_BYTES // (1024 * 1024)} MB).")

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            rate = wf.getframerate()
            frames = wf.getnframes()
            raw = wf.readframes(frames)
    except Exception as exc:
        raise AudioFormatError(f"Invalid WAV audio: {exc}") from exc

    if rate <= 0 or frames <= 0 or channels <= 0:
        raise AudioFormatError("Audio clip contains no samples.")

    duration = frames / float(rate)
    if duration > MAX_DURATION_SECONDS:
        raise AudioFormatError(f"Audio clip is too long ({duration:.0f}s; max {int(MAX_DURATION_SECONDS)}s).")

    # A clip cut off mid-frame: keep only whole frames.
    frame_bytes = sampwidth * channels
    raw = raw[: len(raw) // frame_bytes * frame_bytes]
    if not raw:
        raise AudioFormatError("Audio clip contains no complete samples.")

    if sampwidth == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise AudioFormatError(f"Unsupported WAV sample width: {sampwidth * 8}-bit.")

    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)

    if rate != SAMPLE_RATE:
        target_len = max(1, int(round(len(samples) * SAMPLE_RATE / float(rate))))
        x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
        samples = np.interp(x_new, x_old, samples).astype(np.float32)

    return np.ascontiguousarray(samples, dtype=np.float32), duration


class Runtime(ABC):
    """Minimal pluggable interface for local STT runtimes."""

    id: str = "base"

    @abstractmethod
    def available(self) -> bool:
        """Whether this runtime's Python package is installed."""

    @abstractmethod
    def devices(self) -> list[dict[str, Any]]:
        """Available compute devices: [{id, name, type ('cpu'|'gpu'), backend}]."""

    @abstractmethod
    def load(self, model_path: Path, device: str = "auto", need_bytes: int | None = None) -> str:
        """Loads `model_path` on `device` ('auto'|'cpu'|'gpu') and returns resolved device label.
        `need_bytes` is the model's GPU memory estimate, so auto skips a GPU without room."""

    @abstractmethod
    def transcribe(self, pcm16k: np.ndarray, language: str | None = None, mode: str = "clean") -> str:
        """Transcribes 16 kHz mono float32 PCM to text."""

    @abstractmethod
    def unload(self) -> None:
        """Releases any cached model."""

    def run(
        self,
        model_path: Path,
        device: str,
        pcm16k: np.ndarray,
        language: str | None,
        mode: str,
        need_bytes: int | None = None,
    ) -> tuple[str, str, float]:
        """Loads `model_path` and transcribes as one step, so a concurrent
        request can't swap the model in between. Returns (text, resolved
        device, seconds spent transcribing, load excluded)."""
        resolved = self.load(model_path, device, need_bytes=need_bytes)
        t0 = time.perf_counter()
        text = self.transcribe(pcm16k, language=language, mode=mode)
        return text, resolved, time.perf_counter() - t0

    def hold(self) -> None:
        """Keeps the model loaded until `release`, while a stream uses it."""

    def release(self) -> None:
        """Ends a `hold`."""

    def unload_if(self, model_path: Path) -> bool:
        """Unloads only when `model_path` is the loaded model."""
        self.unload()
        return True


def _model_kwargs(mod: Any, backend_obj: Any) -> dict[str, Any]:
    """Model() arguments for a chosen device. transcribe.cpp takes the backend
    kind as a string (`backend="vulkan"`) and the exact device separately
    (`device=<BackendDevice>`), so a machine with two Vulkan GPUs gets the one
    that was picked."""
    if backend_obj is None:
        return {}
    try:
        params = inspect.signature(mod.Model).parameters
    except (TypeError, ValueError):
        params = {}
    if isinstance(backend_obj, str):
        return {"backend": backend_obj} if "backend" in params else {}
    kwargs: dict[str, Any] = {}
    kind = getattr(backend_obj, "kind", None)
    if "backend" in params and isinstance(kind, str) and kind:
        kwargs["backend"] = kind
    if "device" in params:
        kwargs["device"] = backend_obj
    return kwargs


# Auto uses a GPU only with at least this much free memory (model ~0.75 GB + room).
AUTO_GPU_MIN_FREE_BYTES = 1_000_000_000
# After a failed GPU load, auto stays on the CPU this long before trying again.
AUTO_GPU_RETRY_SECONDS = 60.0


class TranscribeCppRuntime(Runtime):
    """Runtime backed by `transcribe-cpp` (GGML, CPU / Vulkan / CUDA / Metal)."""

    id = "transcribe_cpp"

    def __init__(self) -> None:
        # Re-entrant: run() holds it across load() and transcribe(), which take it too.
        self._lock = threading.RLock()
        self._model: Any = None
        self._loaded_path: Path | None = None
        self._loaded_device_req: str | None = None
        self._resolved_device: str = "cpu"
        # When auto last failed to load on a GPU (monotonic time), so it
        # doesn't retry the GPU on every clip.
        self._auto_gpu_failed_at: float | None = None
        self._idle = IdleUnload(self._lock, self.unload, idle_seconds)

    def _import(self) -> Any | None:
        try:
            import transcribe_cpp  # type: ignore[import-not-found]

            return transcribe_cpp
        except Exception:
            return None

    def available(self) -> bool:
        return self._import() is not None

    def _describe_device(self, dev: Any, idx: int) -> dict[str, Any]:
        raw_type = str(
            getattr(dev, "device_type", None)
            or getattr(dev, "type", None)
            or getattr(dev, "backend", None)
            or ""
        ).lower()
        name = str(
            getattr(dev, "name", None)
            or getattr(dev, "description", None)
            or dev
        ).strip()
        lower = f"{raw_type} {name}".lower()
        if "cuda" in lower:
            backend = "cuda"
            kind = "gpu"
        elif "vulkan" in lower:
            backend = "vulkan"
            kind = "gpu"
        elif "metal" in lower:
            backend = "metal"
            kind = "gpu"
        elif "gpu" in lower or "igpu" in lower:
            backend = raw_type or "gpu"
            kind = "gpu"
        else:
            backend = "cpu"
            kind = "cpu"
        description = str(getattr(dev, "description", "") or "").strip()
        free = getattr(dev, "memory_free", None)
        total = getattr(dev, "memory_total", None)
        return {
            "id": str(getattr(dev, "id", idx)),
            "name": name or backend.upper(),
            # The model name ("NVIDIA GeForce RTX 4060 Laptop GPU"), not "Vulkan1".
            "label": description or name or backend.upper(),
            "type": kind,
            "backend": backend,
            # Integrated GPUs share system RAM and are slower; Auto avoids them.
            "integrated": raw_type == "igpu",
            "memory_free_bytes": free if isinstance(free, int) else None,
            "memory_total_bytes": total if isinstance(total, int) else None,
            "_raw": dev,
        }

    def devices(self) -> list[dict[str, Any]]:
        mod = self._import()
        if mod is None:
            return []
        try:
            raw_list = list(mod.backends())
        except Exception:
            return []
        out = []
        for idx, dev in enumerate(raw_list):
            desc = self._describe_device(dev, idx)
            out.append({k: v for k, v in desc.items() if not k.startswith("_")})
        return out

    def _pick_backend(self, mod: Any, device: str, need_bytes: int | None = None) -> tuple[Any | None, str]:
        try:
            raw_list = list(mod.backends())
        except Exception:
            raw_list = []
        described = [self._describe_device(d, i) for i, d in enumerate(raw_list)]
        # Best GPU first: discrete before integrated, then the most free memory.
        gpus = sorted(
            (d for d in described if d["type"] == "gpu"),
            key=lambda d: (d["integrated"], -(d["memory_free_bytes"] or 0)),
        )
        cpus = [d for d in described if d["type"] == "cpu"]

        if device == "cpu":
            if cpus:
                return cpus[0]["_raw"], "CPU"
            return "cpu", "CPU"
        if device == "gpu":
            if not gpus:
                raise DeviceUnavailableError(
                    "GPU was selected, but no GPU backend is available. Switch to CPU in Voice settings."
                )
            pick = gpus[0]
            return pick["_raw"], f"{pick['label']} ({pick['backend'].title()})"
        # auto: a discrete GPU with room for the model, else CPU. Integrated
        # GPUs are skipped (often slower than the CPU), and so is a GPU that
        # another app (an LLM server) has nearly filled.
        need = max(AUTO_GPU_MIN_FREE_BYTES, need_bytes or 0)
        roomy = [
            d for d in gpus
            if not d["integrated"] and (d["memory_free_bytes"] is None or d["memory_free_bytes"] >= need)
        ]
        if roomy:
            pick = roomy[0]
            return pick["_raw"], f"{pick['label']} ({pick['backend'].title()})"
        if cpus:
            return cpus[0]["_raw"], "CPU"
        return None, "CPU"

    def load(self, model_path: Path, device: str = "auto", need_bytes: int | None = None) -> str:
        mod = self._import()
        if mod is None:
            raise RuntimeUnavailableError("The voice runtime is not installed. Run: uv sync --group voice")
        with self._lock:
            cached = self._model is not None and self._loaded_path == model_path and self._loaded_device_req == device
            backend_obj: Any = None
            label = ""
            if cached:
                if device != "auto" or self._resolved_device != "CPU":
                    self._idle.used()
                    return self._resolved_device
                # Auto fell back to the CPU earlier: move to the GPU once it
                # has room again (an LLM unloaded). Only upward: a model on
                # the GPU makes that GPU look full, which isn't a reason to leave.
                if self._auto_gpu_failed_at is not None and time.monotonic() - self._auto_gpu_failed_at < AUTO_GPU_RETRY_SECONDS:
                    self._idle.used()
                    return self._resolved_device
                backend_obj, label = self._pick_backend(mod, device, need_bytes)
                if label == "CPU":
                    self._idle.used()
                    return self._resolved_device

            if not label:
                backend_obj, label = self._pick_backend(mod, device, need_bytes)
            self._model = None
            try:
                self._model = mod.Model(str(model_path), **_model_kwargs(mod, backend_obj))
            except Exception:
                # Auto picked a GPU but the model didn't fit (memory reported
                # wrongly, or taken meanwhile): run it on the CPU instead.
                if device != "auto" or label == "CPU":
                    raise
                self._auto_gpu_failed_at = time.monotonic()
                backend_obj, label = self._pick_backend(mod, "cpu")
                self._model = mod.Model(str(model_path), **_model_kwargs(mod, backend_obj))
            self._loaded_path = model_path
            self._loaded_device_req = device
            self._resolved_device = label
            self._idle.used()
            return label

    def _run(self, session: Any, pcm: np.ndarray, language: str | None, mode: str) -> str:
        run_fn = getattr(session, "run", None) or getattr(session, "transcribe", None)
        if run_fn is None:
            raise RuntimeError("transcribe_cpp session has no run() method")
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(run_fn).parameters
        except (TypeError, ValueError):
            params = {}
        if language and language != "auto" and "language" in params:
            kwargs["language"] = language
        # transcribe.cpp's name for the style. Without it the model's default
        # (verbatim) applies, so "clean" would keep every um and uh.
        if "transcript_style" in params:
            kwargs["transcript_style"] = "verbatim" if mode == "verbatim" else "clean"
        # Word timestamps are on by default and unused here: skip that work.
        if "timestamps" in params:
            kwargs["timestamps"] = "none"
        result = run_fn(pcm, **kwargs)
        if isinstance(result, str):
            return result.strip()
        text = getattr(result, "text", None)
        if isinstance(text, str):
            return text.strip()
        return str(result or "").strip()

    def transcribe(self, pcm16k: np.ndarray, language: str | None = None, mode: str = "clean") -> str:
        with self._lock:
            if self._model is None:
                raise RuntimeError("Model is not loaded.")
            # One call: transcribe.cpp splits audio over 30 s itself with the
            # model's reference chunker (35 s pieces cut at the quietest
            # 100 ms), which is what the published accuracy was measured on.
            with self._model.session() as session:
                return self._run(session, pcm16k, language, mode)

    def run(
        self,
        model_path: Path,
        device: str,
        pcm16k: np.ndarray,
        language: str | None,
        mode: str,
        need_bytes: int | None = None,
    ) -> tuple[str, str, float]:
        with self._lock:
            try:
                return super().run(model_path, device, pcm16k, language, mode, need_bytes)
            finally:
                if self._model is not None:
                    self._idle.used()

    def hold(self) -> None:
        self._idle.hold()

    def release(self) -> None:
        self._idle.release()

    def unload_if(self, model_path: Path) -> bool:
        with self._lock:
            if self._loaded_path != model_path:
                return False
            self.unload()
            return True

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_path = None
            self._loaded_device_req = None


class TinyAsrRuntime(Runtime):
    """Runtime backed by TinyASR on LiteRT (`ai-edge-litert`, CPU XNNPACK)."""

    id = "tinyasr_litert"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._model: Any = None
        self._loaded_path: Path | None = None
        self._idle = IdleUnload(self._lock, self.unload, idle_seconds)

    def available(self) -> bool:
        import importlib.util

        try:
            return importlib.util.find_spec("ai_edge_litert") is not None
        except (ImportError, ValueError):
            return False

    def devices(self) -> list[dict[str, Any]]:
        if not self.available():
            return []
        return [
            {
                "id": "cpu",
                "name": "CPU",
                "label": "CPU (XNNPACK)",
                "type": "cpu",
                "backend": "cpu",
                "integrated": False,
                "memory_free_bytes": None,
                "memory_total_bytes": None,
            }
        ]

    def _pack_dir(self, model_path: Path) -> Path:
        if (model_path / "encoder_int4.tflite").is_file():
            return model_path
        for sub in sorted(model_path.iterdir()) if model_path.is_dir() else []:
            if sub.is_dir() and (sub / "encoder_int4.tflite").is_file():
                return sub
        return model_path

    def load(self, model_path: Path, device: str = "auto", need_bytes: int | None = None) -> str:
        if not self.available():
            raise RuntimeUnavailableError("The TinyASR runtime is not installed. Run: uv sync --group voice")
        with self._lock:
            if self._model is not None and self._loaded_path == model_path:
                self._idle.used()
                return "CPU"
            from pos.voice.tinyasr_backend import TinyAsrModel

            pack_dir = self._pack_dir(model_path)
            self._model = TinyAsrModel(pack_dir, threads=min(4, os.cpu_count() or 4))
            self._loaded_path = model_path
            self._idle.used()
            return "CPU"

    def transcribe(self, pcm16k: np.ndarray, language: str | None = None, mode: str = "clean") -> str:
        with self._lock:
            if self._model is None:
                raise RuntimeError("Model is not loaded.")
            lang = language if language and language != "auto" else "en"
            return self._model.transcribe(pcm16k, language=lang)

    def run(
        self,
        model_path: Path,
        device: str,
        pcm16k: np.ndarray,
        language: str | None,
        mode: str,
        need_bytes: int | None = None,
    ) -> tuple[str, str, float]:
        with self._lock:
            try:
                return super().run(model_path, device, pcm16k, language, mode, need_bytes)
            finally:
                if self._model is not None:
                    self._idle.used()

    def hold(self) -> None:
        self._idle.hold()

    def release(self) -> None:
        self._idle.release()

    def unload_if(self, model_path: Path) -> bool:
        with self._lock:
            if self._loaded_path != model_path:
                return False
            self.unload()
            return True

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_path = None


_runtimes: dict[str, Runtime] = {
    "transcribe_cpp": TranscribeCppRuntime(),
    "tinyasr_litert": TinyAsrRuntime(),
}
_override: Runtime | None = None


def get_runtime(name: str = "transcribe_cpp") -> Runtime:
    if _override is not None:
        return _override
    if name not in _runtimes:
        raise RuntimeUnavailableError(f"Unknown voice runtime: {name}")
    return _runtimes[name]


def set_runtime_override(rt: Runtime | None) -> None:
    """Replaces the active runtime (for tests)."""
    global _override
    _override = rt
