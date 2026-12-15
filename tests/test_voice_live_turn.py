"""Tests for Smart Turn end-of-turn detection and TurnPolicy."""

from __future__ import annotations

import time

import numpy as np
import pytest

from pos.voice.live import assets, config
from pos.voice.live.segmenter import Pause, Silence
from pos.voice.live.turn import SmartTurn, TurnPolicy, whisper_log_mel


class FakeTurnModel:
    def __init__(self, prob: float | Exception) -> None:
        self._prob = prob
        self.calls: list[int] = []

    def finished(self, audio: np.ndarray) -> float:
        self.calls.append(len(audio))
        if isinstance(self._prob, Exception):
            raise self._prob
        return self._prob


def test_finished_on_pause_ends_turn():
    model = FakeTurnModel(0.9)
    policy = TurnPolicy(model, wait="normal")
    ev = Pause(audio_tail=np.zeros(16000, dtype=np.float32), silence_ms=320)
    assert policy.on_pause(ev) is True
    assert len(model.calls) == 1


def test_pause_mid_sentence_waits():
    model = FakeTurnModel(0.1)
    policy = TurnPolicy(model, wait="normal")
    ev = Pause(audio_tail=np.zeros(16000, dtype=np.float32), silence_ms=320)
    assert policy.on_pause(ev) is False
    assert policy.on_silence(Silence(ms=1000)) is False
    assert policy.on_silence(Silence(ms=2499)) is False
    assert policy.on_silence(Silence(ms=2500)) is True


def test_wait_setting_changes_timeout():
    model = FakeTurnModel(0.1)
    fast = TurnPolicy(model, wait="fast")
    assert fast.on_silence(Silence(ms=1100)) is False
    assert fast.on_silence(Silence(ms=1200)) is True

    patient = TurnPolicy(model, wait="patient")
    assert patient.on_silence(Silence(ms=2500)) is False
    assert patient.on_silence(Silence(ms=4000)) is True


def test_model_error_falls_back_to_timeout():
    model = FakeTurnModel(RuntimeError("onnx crash"))
    policy = TurnPolicy(model, wait="normal")
    ev = Pause(audio_tail=np.zeros(16000, dtype=np.float32), silence_ms=320)
    assert policy.on_pause(ev) is False
    assert policy.on_silence(Silence(ms=1500)) is False
    assert policy.on_silence(Silence(ms=2500)) is True


def test_whisper_log_mel_shape():
    clip = np.zeros(config.SAMPLE_RATE * 2, dtype=np.float32)
    feats = whisper_log_mel(clip)
    assert feats.shape == (1, 80, 800)
    assert feats.dtype == np.float32


@pytest.mark.skipif(
    not assets.installed().get("smart-turn-v3", False),
    reason="Smart Turn v3 model not installed",
)
def test_smart_turn_smoke_latency():
    model = SmartTurn()
    clip = np.zeros(config.SAMPLE_RATE * 2, dtype=np.float32)
    # Warm-up once, then measure
    _ = model.finished(clip)
    t0 = time.perf_counter()
    prob = model.finished(clip)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert 0.0 <= prob <= 1.0
    assert elapsed_ms < 100.0
