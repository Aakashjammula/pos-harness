"""Rebuffers audio frames for VAD and cuts continuous speech into padded pieces."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time

from pos.lazy import np
from pos.voice.live import config
from pos.voice.live.vad import Vad


@dataclass(slots=True)
class Speech:
    """Speech has started in the current turn."""


@dataclass(slots=True)
class Piece:
    """A finished speech piece with pre- and post-padding."""

    audio: np.ndarray


@dataclass(slots=True)
class Pause:
    """A pause of at least PIECE_SILENCE_MS after speech."""

    audio_tail: np.ndarray
    silence_ms: int


@dataclass(slots=True)
class Silence:
    """Continued silence tick after a Pause (every ~100 ms)."""

    ms: int


SegEvent = Speech | Piece | Pause | Silence


class Segmenter:
    """Feeds arbitrary-sized float32 frames through a 512-sample VAD and emits segment events."""

    def __init__(self, vad: Vad, sr: int = config.SAMPLE_RATE) -> None:
        self._vad = vad
        self._sr = sr
        self._win = config.VAD_WINDOW_SAMPLES
        self._win_ms = (self._win * 1000.0) / self._sr
        self._pad_samples = int(config.PAD_MS * self._sr // 1000)
        self._piece_cap_samples = int(config.PIECE_CAP_S * self._sr)
        self._turn_tail_samples = int(config.TURN_INPUT_S * self._sr)
        self._turn_cap_samples = int(config.MAX_DURATION_SECONDS * self._sr)

        self._pending = np.empty(0, dtype=np.float32)
        self._preroll: deque[np.ndarray] = deque()
        self._preroll_samples = 0

        self._in_turn = False
        self._in_speech = False
        self._waiting_pause = False

        self._cand: list[np.ndarray] = []
        self._cand_ms = 0.0
        self._piece: list[np.ndarray] = []
        self._piece_samples = 0
        self._turn: deque[np.ndarray] = deque()
        self._turn_samples = 0

        self._silence_ms = 0.0
        self._next_silence_tick_ms = 0.0
        self._speech_ms_in_turn = 0.0
        self._last_speech_at: float | None = None

    @property
    def speech_ms(self) -> float:
        """Total confirmed speech duration in the current turn (ms)."""
        return self._speech_ms_in_turn

    @property
    def last_speech_at(self) -> float | None:
        """Monotonic timestamp (seconds) of the last confirmed speech window in the current turn."""
        return self._last_speech_at

    def turn_audio(self) -> np.ndarray:
        if not self._turn:
            return np.empty(0, dtype=np.float32)
        return np.concatenate(tuple(self._turn))

    def new_turn(self) -> None:
        self._in_turn = False
        self._in_speech = False
        self._waiting_pause = False
        self._cand.clear()
        self._cand_ms = 0.0
        self._piece.clear()
        self._piece_samples = 0
        self._turn.clear()
        self._turn_samples = 0
        self._silence_ms = 0.0
        self._next_silence_tick_ms = 0.0
        self._speech_ms_in_turn = 0.0
        self._last_speech_at = None

    def _append_turn(self, chunk: np.ndarray) -> None:
        if len(chunk) == 0:
            return
        self._turn.append(chunk)
        self._turn_samples += len(chunk)
        while self._turn and self._turn_samples > self._turn_cap_samples:
            excess = self._turn_samples - self._turn_cap_samples
            head = self._turn[0]
            if len(head) <= excess:
                self._turn.popleft()
                self._turn_samples -= len(head)
            else:
                self._turn[0] = head[excess:]
                self._turn_samples -= excess

    def _push_preroll(self, window: np.ndarray) -> None:
        self._preroll.append(window)
        self._preroll_samples += len(window)
        while self._preroll and self._preroll_samples - len(self._preroll[0]) >= self._pad_samples:
            dropped = self._preroll.popleft()
            self._preroll_samples -= len(dropped)

    def _take_preroll(self) -> np.ndarray:
        if not self._preroll:
            return np.empty(0, dtype=np.float32)
        buf = np.concatenate(list(self._preroll))
        if len(buf) > self._pad_samples:
            buf = buf[-self._pad_samples :]
        return buf

    def _tail_audio(self) -> np.ndarray:
        full = self.turn_audio()
        if len(full) > self._turn_tail_samples:
            return full[-self._turn_tail_samples :]
        return full

    def push(self, frame: np.ndarray) -> list[SegEvent]:
        arr = np.asarray(frame, dtype=np.float32).reshape(-1)
        if len(arr) == 0:
            return []
        if len(self._pending):
            buf = np.concatenate([self._pending, arr])
        else:
            buf = arr

        events: list[SegEvent] = []
        offset = 0
        total = len(buf)
        while offset + self._win <= total:
            window = buf[offset : offset + self._win]
            offset += self._win
            events.extend(self._step(window))
        self._pending = buf[offset:].copy()
        return events

    def _step(self, window: np.ndarray) -> list[SegEvent]:
        prob = float(self._vad.prob(window))
        events: list[SegEvent] = []

        if not self._in_speech:
            if prob >= config.VAD_START_THRESHOLD:
                self._cand.append(window)
                self._cand_ms += self._win_ms
                if self._cand_ms >= config.SPEECH_START_MS:
                    self._in_speech = True
                    self._waiting_pause = False
                    self._silence_ms = 0.0
                    pre = self._take_preroll()
                    self._piece = ([pre] if len(pre) else []) + list(self._cand)
                    self._piece_samples = sum(len(c) for c in self._piece)
                    if not self._in_turn:
                        self._in_turn = True
                        self._turn.clear()
                        self._turn_samples = 0
                        for c in self._piece:
                            self._append_turn(c)
                        events.append(Speech())
                    else:
                        for c in self._cand:
                            self._append_turn(c)
                    self._speech_ms_in_turn += self._cand_ms
                    self._last_speech_at = time.monotonic()
                    self._cand.clear()
                    self._cand_ms = 0.0
            else:
                # Short blip or continued silence.
                if self._cand:
                    for c in self._cand:
                        self._push_preroll(c)
                        if self._waiting_pause:
                            self._append_turn(c)
                    self._cand.clear()
                    self._cand_ms = 0.0
                self._push_preroll(window)
                if self._waiting_pause:
                    self._append_turn(window)
                    self._silence_ms += self._win_ms
                    if self._silence_ms >= self._next_silence_tick_ms:
                        events.append(Silence(ms=int(round(self._silence_ms))))
                        while self._next_silence_tick_ms <= self._silence_ms:
                            self._next_silence_tick_ms += 100.0
            return events

        # Currently in speech: apply hysteresis.
        self._piece.append(window)
        self._piece_samples += len(window)
        self._append_turn(window)

        if prob >= config.VAD_END_THRESHOLD:
            self._silence_ms = 0.0
            self._speech_ms_in_turn += self._win_ms
            self._last_speech_at = time.monotonic()
            if self._piece_samples >= self._piece_cap_samples:
                audio = np.concatenate(self._piece)
                events.append(Piece(audio=audio))
                self._piece.clear()
                self._piece_samples = 0
            return events

        self._silence_ms += self._win_ms
        if self._silence_ms >= config.PIECE_SILENCE_MS:
            raw_piece = np.concatenate(self._piece)
            silence_samples = int(round(self._silence_ms * self._sr / 1000.0))
            trim = max(0, silence_samples - self._pad_samples)
            if trim > 0 and trim < len(raw_piece):
                raw_piece = raw_piece[:-trim]
            events.append(Piece(audio=raw_piece))
            events.append(Pause(audio_tail=self._tail_audio(), silence_ms=int(round(self._silence_ms))))
            self._piece.clear()
            self._piece_samples = 0
            self._in_speech = False
            self._waiting_pause = True
            self._next_silence_tick_ms = self._silence_ms + 100.0
            # Seed pre-roll with the trailing silence so resumed speech has padding.
            self._preroll.clear()
            self._preroll_samples = 0
            self._push_preroll(window)

        return events
