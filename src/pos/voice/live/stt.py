"""Speech-to-text adapters for hands-free voice mode (batch per piece, streaming)."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

from pos.lazy import np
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

        self._q: queue.Queue[tuple[int, np.ndarray | None, threading.Event | None] | None] = queue.Queue(maxsize=32)
        self._lock = threading.Lock()
        self._gen = 0
        self._pieces: list[str] = []
        self._piece_count = 0
        self._pending_dones: list[threading.Event] = []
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

    @property
    def piece_count(self) -> int:
        with self._lock:
            return self._piece_count

    def piece(self, audio: np.ndarray) -> None:
        arr = np.asarray(audio, dtype=np.float32)
        with self._lock:
            if self._closed:
                return
            gen = self._gen
            try:
                self._q.put_nowait((gen, arr, None))
            except queue.Full:
                log.warning("Batch STT queue full; dropping piece")
                return
            self._piece_count += 1

    def transcribe_full(self, audio: np.ndarray) -> str:
        """Transcribe the full unchopped turn audio in one shot (better for batch models like Cohere)."""
        with self._lock:
            if self._closed:
                return ""
            gen = self._gen
        arr = np.asarray(audio, dtype=np.float32)
        max_samples = int(voice_runtime.MAX_DURATION_SECONDS * voice_runtime.SAMPLE_RATE)
        if len(arr) > max_samples:
            arr = arr[:max_samples]
        try:
            text, _dev, _secs = self._rt.run(
                self._model_path,
                self._device,
                arr,
                self._language,
                self._mode,
                need_bytes=self._need_bytes,
            )
        except Exception as exc:
            log.warning("Batch STT full-turn transcribe failed: %s", exc)
            return ""
        with self._lock:
            if self._closed or gen != self._gen:
                return ""
        return (text or "").strip()

    def finish_turn(self) -> str:
        done_ev = threading.Event()
        with self._lock:
            if self._closed:
                return ""
            gen = self._gen
            self._pending_dones.append(done_ev)
            try:
                self._q.put_nowait((gen, None, done_ev))
                enqueued = True
            except queue.Full:
                enqueued = False
        while not enqueued:
            with self._lock:
                if self._closed:
                    if done_ev in self._pending_dones:
                        self._pending_dones.remove(done_ev)
                    return ""
            try:
                self._q.put((gen, None, done_ev), timeout=0.05)
                enqueued = True
            except queue.Full:
                continue
        done_ev.wait()
        with self._lock:
            if done_ev in self._pending_dones:
                self._pending_dones.remove(done_ev)
            if self._closed or gen != self._gen:
                return ""
            out = " ".join(self._pieces).strip()
            self._pieces.clear()
            self._piece_count = 0
            return out

    def reset(self) -> None:
        with self._lock:
            self._gen += 1
            self._pieces.clear()
            self._piece_count = 0

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._gen += 1
            self._pieces.clear()
            pending = list(self._pending_dones)
            self._pending_dones.clear()
        for ev in pending:
            ev.set()
        while True:
            try:
                self._q.put_nowait(None)
                break
            except queue.Full:
                try:
                    dropped = self._q.get_nowait()
                    if dropped is not None and dropped[2] is not None:
                        dropped[2].set()
                except queue.Empty:
                    break
        self._worker.join(timeout=5.0)


def _stream_family_options(mod: Any, family: str) -> Any | None:
    fam = family.strip().lower()
    if "moonshine" in fam and hasattr(mod, "MoonshineStreamingOptions"):
        return mod.MoonshineStreamingOptions()
    if "parakeet" in fam and hasattr(mod, "ParakeetStreamOptions"):
        return mod.ParakeetStreamOptions()
    if "voxtral" in fam and hasattr(mod, "VoxtralRealtimeStreamOptions"):
        return mod.VoxtralRealtimeStreamOptions()
    return None


class StreamStt:
    """Live streaming speech-to-text adapter wrapping transcribe_cpp `Stream`."""

    kind: Literal["batch", "stream"] = "stream"

    def __init__(
        self,
        stream_factory: Callable[[], Any],
        *,
        on_close_stream: Callable[[Any], None] | None = None,
    ) -> None:
        self._factory = stream_factory
        self._on_close_stream = on_close_stream
        self._lock = threading.Lock()
        self._stream: Any | None = None
        self._last_partial = ""
        self._closed = False

    def _ensure_stream(self) -> Any | None:
        if self._closed:
            return None
        if self._stream is None:
            self._stream = self._factory()
        return self._stream

    def _close_current(self) -> None:
        cur = self._stream
        self._stream = None
        self._last_partial = ""
        if cur is None:
            return
        if self._on_close_stream is not None:
            try:
                self._on_close_stream(cur)
                return
            except Exception:
                pass
        if hasattr(cur, "reset"):
            try:
                cur.reset()
            except Exception:
                pass

    def _read_text(self, stream: Any) -> str:
        t = stream.text()
        if isinstance(t, str):
            return t.strip()
        display = getattr(t, "display", None)
        if isinstance(display, str):
            return display.strip()
        full = getattr(t, "full", None)
        if isinstance(full, str):
            return full.strip()
        return str(t or "").strip()

    def feed(self, frame: np.ndarray) -> str | None:
        with self._lock:
            stream = self._ensure_stream()
            if stream is None:
                return None
            try:
                stream.feed(np.asarray(frame, dtype=np.float32))
                text = self._read_text(stream)
            except Exception as exc:
                log.warning("Stream STT feed failed: %s", exc)
                return None
            if text and text != self._last_partial:
                self._last_partial = text
                return text
            return None

    def piece(self, audio: np.ndarray) -> None:
        # Streaming models consume frames directly via feed().
        return None

    def finish_turn(self) -> str:
        with self._lock:
            stream = self._stream
            if stream is None:
                return ""
            try:
                stream.finalize()
                final_text = self._read_text(stream)
            except Exception as exc:
                log.warning("Stream STT finalize failed: %s", exc)
                final_text = self._last_partial
            self._close_current()
            return final_text

    def reset(self) -> None:
        with self._lock:
            self._close_current()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._close_current()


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
    need_bytes = model.get("vram_estimate_bytes")

    if model.get("streaming"):
        sessions: dict[int, Any] = {}

        def _open_stream() -> Any:
            # Held while the stream is open, so a long pause can't unload the
            # model under it.
            rt.hold()
            try:
                return _start_stream()
            except BaseException:
                rt.release()
                raise

        def _start_stream() -> Any:
            rt.load(model_path, device, need_bytes=need_bytes)
            mod = rt._import() if hasattr(rt, "_import") else None  # type: ignore[attr-defined]
            raw_model = getattr(rt, "_model", None)
            if raw_model is None:
                raise RuntimeError("Streaming STT model is not loaded.")
            sess = raw_model.session()
            if hasattr(sess, "__enter__"):
                sess.__enter__()
            family_opts = _stream_family_options(mod, str(model.get("family") or "")) if mod is not None else None
            kwargs: dict[str, Any] = {
                "language": "en",
                "timestamps": "none",
                "transcript_style": "verbatim" if mode == "verbatim" else "clean",
            }
            if family_opts is not None:
                kwargs["family"] = family_opts
            stream = sess.stream(**kwargs)
            sessions[id(stream)] = sess
            return stream

        def _close_stream(stream: Any) -> None:
            try:
                if hasattr(stream, "reset"):
                    stream.reset()
            finally:
                try:
                    sess = sessions.pop(id(stream), None)
                    if sess is not None and hasattr(sess, "__exit__"):
                        sess.__exit__(None, None, None)
                finally:
                    rt.release()

        return StreamStt(_open_stream, on_close_stream=_close_stream)

    return BatchStt(
        rt,
        model_path,
        device=device,
        language="en",
        mode=mode,
        need_bytes=need_bytes,
        on_piece_text=on_piece_text,
    )
