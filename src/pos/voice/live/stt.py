"""Speech-to-text adapters for hands-free voice mode (batch per piece, streaming)."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from pos.voice import download as voice_download
from pos.voice import runtime as voice_runtime

log = logging.getLogger(__name__)


class SttAdapter(Protocol):
    kind: Literal["batch", "stream"]

    def feed(self, frame: np.ndarray) -> str | None: ...
    def piece(self, audio: np.ndarray) -> None: ...
    def finish_turn(self) -> str: ...
    def reset(self) -> None: ...
    def close(self) -> None: ...


class BatchStt:
    """Transcribes each finished speech piece on a single background worker thread in order."""

    kind: Literal["batch", "stream"] = "batch"

    def __init__(
        self,
        rt: Any,
        model_path: Path,
        *,
        device: str = "auto",
        language: str | None = "en",
        mode: str = "clean",
        need_bytes: int | None = None,
        on_piece_text: Callable[[str], None] | None = None,
    ) -> None:
        self._rt = rt
        self._model_path = model_path
        self._device = device
        self._language = language
        self._mode = mode
        self._need_bytes = need_bytes
        self.on_piece_text = on_piece_text

        self._q: queue.Queue[tuple[int, np.ndarray | None, threading.Event | None] | None] = queue.Queue()
        self._lock = threading.Lock()
        self._gen = 0
        self._pieces: list[str] = []
        self._closed = False

        self._worker = threading.Thread(target=self._run_loop, name="pos-voice-batch-stt", daemon=True)
        self._worker.start()

    def _run_loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            gen, audio, done_ev = item
            if done_ev is not None:
                done_ev.set()
                continue
            if audio is None:
                continue
            with self._lock:
                if gen != self._gen:
                    continue
            try:
                text, _dev, _secs = self._rt.run(
                    self._model_path,
                    self._device,
                    audio,
                    self._language,
                    self._mode,
                    need_bytes=self._need_bytes,
                )
            except Exception as exc:
                log.warning("Batch STT failed on piece: %s", exc)
                continue
            cleaned = (text or "").strip()
            if not cleaned:
                continue
            cb: Callable[[str], None] | None = None
            with self._lock:
                if gen != self._gen:
                    continue
                self._pieces.append(cleaned)
                cb = self.on_piece_text
            if cb is not None:
                try:
                    cb(cleaned)
                except Exception as exc:
                    log.warning("on_piece_text callback failed: %s", exc)

    def feed(self, frame: np.ndarray) -> str | None:
        return None

    def piece(self, audio: np.ndarray) -> None:
        with self._lock:
            if self._closed:
                return
            gen = self._gen
        self._q.put((gen, np.asarray(audio, dtype=np.float32), None))

    def finish_turn(self) -> str:
        with self._lock:
            if self._closed:
                return ""
            gen = self._gen
        done_ev = threading.Event()
        self._q.put((gen, None, done_ev))
        done_ev.wait()
        with self._lock:
            if gen != self._gen:
                return ""
            out = " ".join(self._pieces).strip()
            self._pieces.clear()
            return out

    def reset(self) -> None:
        with self._lock:
            self._gen += 1
            self._pieces.clear()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._gen += 1
            self._pieces.clear()
        self._q.put(None)
        self._worker.join(timeout=5.0)


def make_adapter(
    model: dict[str, Any],
    settings: dict[str, Any],
    *,
    on_piece_text: Callable[[str], None] | None = None,
) -> SttAdapter:
    """Build an STT adapter for `model` and voice `settings`."""
    rt = voice_runtime.get_runtime(str(model.get("runtime", "transcribe_cpp")))
    model_path = voice_download.model_file_path(model)
    device = str(settings.get("device") or "auto")
    mode = str(settings.get("mode") or "clean")
    return BatchStt(
        rt,
        model_path,
        device=device,
        language="en",
        mode=mode,
        need_bytes=model.get("vram_estimate_bytes"),
        on_piece_text=on_piece_text,
    )
