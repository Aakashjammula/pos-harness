"""STT Runtime interface and transcribe.cpp implementation."""

from __future__ import annotations

import inspect
import io
import threading
import wave
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16000
MAX_DURATION_SECONDS = 125.0  # ~2 min cap
MAX_WAV_BYTES = 10 * 1024 * 1024  # 10 MB cap (~5 min @ 16kHz 16-bit mono)
# Cohere Transcribe 2 Nano handles up to ~35 s comfortably in a single window;
# longer clips are split near quiet points around ~30 s.
_MAX_CHUNK_SECONDS = 30.0


class RuntimeUnavailableError(RuntimeError):
    """Raised when the optional voice runtime extra is not installed."""


class DeviceUnavailableError(RuntimeError):
    """Raised when the user requested GPU but no GPU backend is available."""


class AudioFormatError(ValueError):
    """Raised when the uploaded audio clip is invalid or exceeds caps."""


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


def split_long_audio(pcm16k: np.ndarray, max_seconds: float = _MAX_CHUNK_SECONDS) -> list[np.ndarray]:
    """Splits audio longer than `max_seconds` at local quiet points."""
    max_samples = int(max_seconds * SAMPLE_RATE)
    if len(pcm16k) <= max_samples:
        return [pcm16k]

    chunks: list[np.ndarray] = []
    start = 0
    total = len(pcm16k)
    window = int(0.05 * SAMPLE_RATE)  # 50 ms RMS window

    while start < total:
        end = min(total, start + max_samples)
        if end == total:
            chunks.append(pcm16k[start:end])
            break
        # Search for quietest 50 ms window in the last 5 s before `end`.
        search_start = max(start + max_samples // 2, end - 5 * SAMPLE_RATE)
        best_cut = end
        best_energy = float("inf")
        for pos in range(search_start, end - window, window):
            seg = pcm16k[pos : pos + window]
            energy = float(np.mean(seg * seg))
            if energy < best_energy:
                best_energy = energy
                best_cut = pos + window // 2
        chunks.append(pcm16k[start:best_cut])
        start = best_cut
    return chunks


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
    def load(self, model_path: Path, device: str = "auto") -> str:
        """Loads `model_path` on `device` ('auto'|'cpu'|'gpu') and returns resolved device label."""

    @abstractmethod
    def transcribe(self, pcm16k: np.ndarray, language: str | None = None, mode: str = "clean") -> str:
        """Transcribes 16 kHz mono float32 PCM to text."""

    @abstractmethod
    def unload(self) -> None:
        """Releases any cached model."""


class TranscribeCppRuntime(Runtime):
    """Runtime backed by `transcribe-cpp` (GGML, CPU / Vulkan / CUDA / Metal)."""

    id = "transcribe_cpp"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model: Any = None
        self._loaded_path: Path | None = None
        self._loaded_device_req: str | None = None
        self._resolved_device: str = "cpu"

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
        return {
            "id": str(getattr(dev, "id", idx)),
            "name": name or backend.upper(),
            "type": kind,
            "backend": backend,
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

    def _pick_backend(self, mod: Any, device: str) -> tuple[Any | None, str]:
        try:
            raw_list = list(mod.backends())
        except Exception:
            raw_list = []
        described = [self._describe_device(d, i) for i, d in enumerate(raw_list)]
        gpus = [d for d in described if d["type"] == "gpu"]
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
            return pick["_raw"], f"{pick['backend'].title()}: {pick['name']}"
        # auto: prefer GPU if present, else CPU
        if gpus:
            pick = gpus[0]
            return pick["_raw"], f"{pick['backend'].title()}: {pick['name']}"
        if cpus:
            return cpus[0]["_raw"], "CPU"
        return None, "CPU"

    def load(self, model_path: Path, device: str = "auto") -> str:
        mod = self._import()
        if mod is None:
            raise RuntimeUnavailableError("Voice extra is not installed. Run: uv sync --extra voice")
        with self._lock:
            if self._model is not None and self._loaded_path == model_path and self._loaded_device_req == device:
                return self._resolved_device

            backend_obj, label = self._pick_backend(mod, device)
            self._model = None
            kwargs: dict[str, Any] = {}
            if backend_obj is not None:
                try:
                    sig = inspect.signature(mod.Model)
                    if "backend" in sig.parameters:
                        kwargs["backend"] = backend_obj
                    elif "device" in sig.parameters:
                        kwargs["device"] = backend_obj
                except (TypeError, ValueError):
                    kwargs["backend"] = backend_obj
            self._model = mod.Model(str(model_path), **kwargs)
            self._loaded_path = model_path
            self._loaded_device_req = device
            self._resolved_device = label
            return label

    def _run_chunk(self, session: Any, chunk: np.ndarray, language: str | None, mode: str) -> str:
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
        if mode == "verbatim":
            if "verbatim" in params:
                kwargs["verbatim"] = True
            elif "mode" in params:
                kwargs["mode"] = "verbatim"
        elif "mode" in params:
            kwargs["mode"] = "clean"
        result = run_fn(chunk, **kwargs)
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
            chunks = split_long_audio(pcm16k)
            parts: list[str] = []
            with self._model.session() as session:
                for chunk in chunks:
                    text = self._run_chunk(session, chunk, language, mode)
                    if text:
                        parts.append(text)
            return " ".join(parts).strip()

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_path = None
            self._loaded_device_req = None


_runtimes: dict[str, Runtime] = {
    "transcribe_cpp": TranscribeCppRuntime(),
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
