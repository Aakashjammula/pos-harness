"""Tests for VAD and speech segmenter."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from pos.voice.live import assets, config
from pos.voice.live.segmenter import Pause, Piece, Segmenter, Silence, Speech
from pos.voice.live.vad import SileroVad


class FakeVad:
    """Deterministic VAD driven by a sequence of per-window probabilities."""

    def __init__(self, probs: list[float], default: float = 0.0) -> None:
        self._probs = list(probs)
        self._default = default
        self.window_lengths: list[int] = []

    def prob(self, window: np.ndarray) -> float:
        self.window_lengths.append(len(window))
        if self._probs:
            return self._probs.pop(0)
        return self._default


def _frames(n_samples: int, frame_size: int = config.FRAME_SAMPLES) -> list[np.ndarray]:
    audio = np.zeros(n_samples, dtype=np.float32)
    return [audio[i : i + frame_size] for i in range(0, len(audio), frame_size)]


def test_short_blip_is_not_speech():
    # 6 windows * 32 ms = 192 ms (< 250 ms SPEECH_START_MS)
    probs = [0.0] * 10 + [0.9] * 6 + [0.0] * 20
    vad = FakeVad(probs)
    seg = Segmenter(vad)

    events = []
    for frame in _frames(len(probs) * config.VAD_WINDOW_SAMPLES):
        events.extend(seg.push(frame))

    assert not any(isinstance(e, Speech) for e in events)
    assert not any(isinstance(e, Piece) for e in events)
    assert not any(isinstance(e, Pause) for e in events)


def test_speech_then_pause_emits_piece_and_pause():
    # 10 windows pre-roll (320 ms) + 31 windows speech (~992 ms) + 15 windows silence (~480 ms)
    n_pre = 10
    n_speech = 31
    n_sil = 15
    probs = [0.0] * n_pre + [0.9] * n_speech + [0.0] * n_sil
    vad = FakeVad(probs)
    seg = Segmenter(vad)

    events = []
    for frame in _frames(len(probs) * config.VAD_WINDOW_SAMPLES):
        events.extend(seg.push(frame))

    types = [type(e) for e in events]
    assert Speech in types
    assert Piece in types
    assert Pause in types
    assert types.index(Speech) < types.index(Piece) < types.index(Pause)

    piece = next(e for e in events if isinstance(e, Piece))
    expected_samples = n_speech * config.VAD_WINDOW_SAMPLES + 2 * (config.PAD_MS * config.SAMPLE_RATE // 1000)
    assert abs(len(piece.audio) - expected_samples) <= config.VAD_WINDOW_SAMPLES

    pause = next(e for e in events if isinstance(e, Pause))
    assert pause.silence_ms >= config.PIECE_SILENCE_MS
    assert len(pause.audio_tail) <= config.TURN_INPUT_S * config.SAMPLE_RATE
    assert len(pause.audio_tail) > 0


def test_piece_cap_splits_at_20s():
    # 21 seconds of continuous speech = ~657 windows of 512 samples
    n_speech = (21 * config.SAMPLE_RATE) // config.VAD_WINDOW_SAMPLES + 5
    probs = [0.9] * n_speech
    vad = FakeVad(probs)
    seg = Segmenter(vad)

    events = []
    for frame in _frames(len(probs) * config.VAD_WINDOW_SAMPLES):
        events.extend(seg.push(frame))

    pieces = [e for e in events if isinstance(e, Piece)]
    assert len(pieces) >= 1
    cap_samples = config.PIECE_CAP_S * config.SAMPLE_RATE
    assert abs(len(pieces[0].audio) - cap_samples) <= config.VAD_WINDOW_SAMPLES


def test_silence_ticks_after_pause():
    # 10 pre-roll + 15 speech (480 ms) + 10 silence to trigger pause + 32 silence (~1024 ms more)
    probs = [0.0] * 10 + [0.9] * 15 + [0.0] * 45
    vad = FakeVad(probs)
    seg = Segmenter(vad)

    events = []
    for frame in _frames(len(probs) * config.VAD_WINDOW_SAMPLES):
        events.extend(seg.push(frame))

    pause_idx = next(i for i, e in enumerate(events) if isinstance(e, Pause))
    silences = [e for e in events[pause_idx + 1 :] if isinstance(e, Silence)]
    assert len(silences) >= 9
    ms_values = [s.ms for s in silences]
    assert ms_values == sorted(ms_values)
    assert len(set(ms_values)) == len(ms_values)


def test_frames_rebuffered_to_512():
    vad = FakeVad([0.0] * 100)
    seg = Segmenter(vad)

    # Push 20 ms frames (320 samples each): 16 frames = 5120 samples = exactly 10 windows of 512
    for frame in _frames(16 * config.FRAME_SAMPLES, frame_size=config.FRAME_SAMPLES):
        seg.push(frame)

    assert len(vad.window_lengths) == 10
    assert all(n == config.VAD_WINDOW_SAMPLES for n in vad.window_lengths)


def test_turn_audio_capped_at_max_duration():
    # Push 125 seconds of continuous speech; turn_audio must stay <= 120 s.
    n_windows = (125 * config.SAMPLE_RATE) // config.VAD_WINDOW_SAMPLES + 5
    vad = FakeVad([0.9] * n_windows)
    seg = Segmenter(vad)

    chunk = np.zeros(config.VAD_WINDOW_SAMPLES * 100, dtype=np.float32)
    pushed = 0
    total = n_windows * config.VAD_WINDOW_SAMPLES
    while pushed < total:
        seg.push(chunk[: min(len(chunk), total - pushed)])
        pushed += len(chunk)

    assert len(seg.turn_audio()) == config.MAX_DURATION_SECONDS * config.SAMPLE_RATE


_SPEECH_CLIP = Path(__file__).parent / "data" / "voice_live" / "speech_3s.wav"


@pytest.mark.skipif(
    not assets.installed().get("silero-vad", False) or not _SPEECH_CLIP.is_file(),
    reason="Silero VAD model or speech_3s.wav not installed",
)
def test_silero_on_echo_recording():
    with wave.open(str(_SPEECH_CLIP), "rb") as wf:
        assert wf.getframerate() == 16000
        raw = wf.readframes(wf.getnframes())
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    # Append 0.5 s silence so trailing speech flushes into a Piece
    audio = np.concatenate([audio, np.zeros(8000, dtype=np.float32)])

    seg = Segmenter(SileroVad())
    events = []
    for i in range(0, len(audio), config.FRAME_SAMPLES):
        events.extend(seg.push(audio[i : i + config.FRAME_SAMPLES]))

    assert any(isinstance(e, Piece) for e in events)
