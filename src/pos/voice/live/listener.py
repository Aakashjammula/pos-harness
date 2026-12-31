"""Voice mode listener: glues Segmenter, TurnPolicy, SttAdapter, commands, and echo guard."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from typing import Any

from pos.lazy import np
from pos.voice.live import commands, config
from pos.voice.live.segmenter import Pause, Piece, Segmenter, Silence, Speech
from pos.voice.live.stt import SttAdapter
from pos.voice.live.turn import TurnPolicy


class Listener:
    """Processes incoming PCM16 audio frames and emits voice session events."""

    def __init__(
        self,
        segmenter: Segmenter,
        policy: TurnPolicy,
        stt: SttAdapter,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        self._segmenter = segmenter
        self._policy = policy
        self._stt = stt
        self._emit = emit

        self._lock = threading.Lock()
        self._speaking = False
        self._speaking_words: set[str] = set()
        self._busy = False
        self._barged_in = False
        self._closed = False

        self._level_samples = 0
        self._level_sq_sum = 0.0
        self._level_period = config.SAMPLE_RATE // 5  # 5 Hz (3200 samples)

        if hasattr(stt, "on_piece_text"):
            stt.on_piece_text = self._on_piece_text  # type: ignore[attr-defined]

    def set_speaking(self, on: bool, text: str = "") -> None:
        with self._lock:
            self._speaking = bool(on)
            self._speaking_words = set(commands.words(text)) if on and text else set()
            if not on:
                self._barged_in = False

    def set_busy(self, on: bool) -> None:
        with self._lock:
            self._busy = bool(on)

    def _passes_echo_guard(self, text: str) -> bool:
        """True if `text` is real speech (not backchannel and >= BARGE_MIN_WORDS novel words)."""
        if commands.is_backchannel(text):
            return False
        with self._lock:
            spoken = set(self._speaking_words)
        heard = commands.words(text)
        novel = [w for w in heard if w not in spoken]
        return len(novel) >= config.BARGE_MIN_WORDS

    def _maybe_early_barge_in(self, text: str) -> None:
        with self._lock:
            if not self._speaking or self._barged_in:
                return
        cmd = commands.match(text)
        if cmd in ("stop", "stop_listening"):
            with self._lock:
                if self._speaking and not self._barged_in:
                    self._barged_in = True
                else:
                    return
            self._emit({"type": "barge_in"})
            return
        if self._segmenter.speech_ms < config.BARGE_MIN_MS:
            return
        if self._passes_echo_guard(text):
            with self._lock:
                if self._speaking and not self._barged_in:
                    self._barged_in = True
                else:
                    return
            self._emit({"type": "barge_in"})

    def _on_piece_text(self, text: str) -> None:
        self._emit({"type": "segment", "text": text})
        self._maybe_early_barge_in(text)

    def frame(self, pcm16: bytes) -> None:
        if len(pcm16) % 2 != 0:
            raise ValueError("Audio frame must be 16-bit PCM (even byte length).")
        if not pcm16:
            return
        with self._lock:
            if self._closed:
                return

        arr = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0

        # Mic level meter at <= 5/s.
        self._level_samples += len(arr)
        self._level_sq_sum += float(np.dot(arr, arr))
        if self._level_samples >= self._level_period:
            rms = math.sqrt(self._level_sq_sum / max(1, self._level_samples))
            db = round(20.0 * math.log10(max(rms, 1e-6)), 1)
            self._level_samples = 0
            self._level_sq_sum = 0.0
            self._emit({"type": "level", "db": db})

        partial = self._stt.feed(arr)
        if partial:
            self._emit({"type": "partial", "text": partial})
            self._maybe_early_barge_in(partial)

        events = self._segmenter.push(arr)
        for ev in events:
            if isinstance(ev, Speech):
                self._emit({"type": "speech_start"})
            elif isinstance(ev, Piece):
                self._stt.piece(ev.audio)
            elif isinstance(ev, Pause):
                if self._policy.on_pause(ev):
                    self._finish_turn()
            elif isinstance(ev, Silence):
                if self._policy.on_silence(ev):
                    self._finish_turn()

    def _finish_turn(self) -> None:
        last_speech_at = getattr(self._segmenter, "last_speech_at", None)
        multi_piece = getattr(self._stt, "piece_count", 0) > 1
        turn_audio = self._segmenter.turn_audio() if multi_piece and hasattr(self._segmenter, "turn_audio") else None
        if multi_piece and turn_audio is not None and len(turn_audio) > 0 and hasattr(self._stt, "transcribe_full"):
            self._stt.reset()
            text = self._stt.transcribe_full(turn_audio).strip()
        else:
            text = self._stt.finish_turn().strip()
        self._segmenter.new_turn()
        speech_end_ms = max(0, round((time.monotonic() - last_speech_at) * 1000)) if last_speech_at is not None else 0
        with self._lock:
            if self._closed:
                return
            speaking = self._speaking
            already_barged = self._barged_in
            self._barged_in = False

        if not text:
            return

        cmd = commands.match(text)
        if speaking:
            if cmd in ("stop", "stop_listening"):
                self._emit({"type": "command", "name": cmd})
                return
            if not self._passes_echo_guard(text):
                return
            if not already_barged:
                self._emit({"type": "barge_in"})
            self._emit({"type": "turn", "text": text, "speech_end_ms": speech_end_ms})
            return

        if cmd is not None:
            self._emit({"type": "command", "name": cmd})
            return

        self._emit({"type": "turn", "text": text, "speech_end_ms": speech_end_ms})

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stt.close()
