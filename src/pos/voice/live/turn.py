"""End-of-turn detection using Smart Turn v3 (ONNX) and silence fallback policy."""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from pos.lazy import np
from pos.voice.live import assets, config
from pos.voice.live.segmenter import Pause, Silence

log = logging.getLogger(__name__)

_N_FFT = 400
_HOP_LENGTH = 160
_N_MELS = 80
_CHUNK_SAMPLES = config.TURN_INPUT_S * config.SAMPLE_RATE  # 128,000 samples (8 s)
_N_FRAMES = _CHUNK_SAMPLES // _HOP_LENGTH  # 800 frames


def _hz_to_mel_slaney(hz: np.ndarray | float) -> np.ndarray:
    f = np.asarray(hz, dtype=np.float64)
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = np.log(6.4) / 27.0
    return np.where(f >= min_log_hz, min_log_mel + np.log(np.maximum(f, 1e-12) / min_log_hz) / logstep, f / f_sp)


def _mel_to_hz_slaney(mel: np.ndarray) -> np.ndarray:
    m = np.asarray(mel, dtype=np.float64)
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = np.log(6.4) / 27.0
    return np.where(m >= min_log_mel, min_log_hz * np.exp(logstep * (m - min_log_mel)), f_sp * m)


@lru_cache(maxsize=1)
def _whisper_mel_filters() -> np.ndarray:
    """80-bin Slaney-normalized mel filterbank matching Hugging Face WhisperFeatureExtractor."""
    n_freqs = _N_FFT // 2 + 1
    fft_freqs = np.linspace(0.0, config.SAMPLE_RATE / 2.0, n_freqs, dtype=np.float64)
    mel_min = float(_hz_to_mel_slaney(0.0))
    mel_max = float(_hz_to_mel_slaney(config.SAMPLE_RATE / 2.0))
    mel_pts = np.linspace(mel_min, mel_max, _N_MELS + 2, dtype=np.float64)
    hz_pts = _mel_to_hz_slaney(mel_pts)

    f_diff = np.diff(hz_pts)
    ramps = hz_pts[:, None] - fft_freqs[None, :]
    weights = np.zeros((_N_MELS, n_freqs), dtype=np.float64)
    for i in range(_N_MELS):
        lower = -ramps[i] / f_diff[i]
        upper = ramps[i + 2] / f_diff[i + 1]
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / (hz_pts[2 : _N_MELS + 2] - hz_pts[:_N_MELS])
    weights *= enorm[:, None]
    return weights.astype(np.float32)


@lru_cache(maxsize=1)
def _hann_window() -> np.ndarray:
    # Periodic Hann window matching torch.hann_window(400, periodic=True).
    return (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(_N_FFT, dtype=np.float64) / _N_FFT)).astype(np.float32)


def whisper_log_mel(audio: np.ndarray) -> np.ndarray:
    """Convert 16 kHz float32 audio (last ≤ 8 s, left-padded) to Whisper log-mel `[1, 80, 800]`."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if len(x) >= _CHUNK_SAMPLES:
        x = x[-_CHUNK_SAMPLES:]
    else:
        padded = np.zeros(_CHUNK_SAMPLES, dtype=np.float32)
        padded[-len(x) :] = x
        x = padded

    # Reflect-pad by n_fft // 2 on both sides (matching torch.stft center=True).
    pad = _N_FFT // 2
    x_pad = np.pad(x, (pad, pad), mode="reflect")
    # Frame into (_N_FRAMES + 1) windows, then drop the last frame like WhisperFeatureExtractor.
    n_total = 1 + (len(x_pad) - _N_FFT) // _HOP_LENGTH
    n_use = min(_N_FRAMES, n_total)
    stride = x_pad.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        x_pad,
        shape=(n_use, _N_FFT),
        strides=(stride * _HOP_LENGTH, stride),
    )
    windowed = frames * _hann_window()[None, :]
    spec = np.fft.rfft(windowed, n=_N_FFT, axis=1)
    magnitudes = (spec.real**2 + spec.imag**2).astype(np.float32)  # (n_use, 201)

    mel_spec = _whisper_mel_filters() @ magnitudes.T  # (80, n_use)
    log_spec = np.log10(np.maximum(mel_spec, 1e-10))
    log_spec = np.maximum(log_spec, log_spec.max() - 8.0)
    log_spec = (log_spec + 4.0) / 4.0

    if log_spec.shape[1] < _N_FRAMES:
        out = np.zeros((_N_MELS, _N_FRAMES), dtype=np.float32)
        out[:, : log_spec.shape[1]] = log_spec
        log_spec = out

    return log_spec[np.newaxis, :, :].astype(np.float32)


class TurnModel(Protocol):
    """Returns probability in [0, 1] that the speaker has finished their turn."""

    def finished(self, audio: np.ndarray) -> float: ...


class SmartTurn:
    """Pipecat Smart Turn v3 ONNX turn-completion classifier."""

    def __init__(self, model_path: Path | None = None) -> None:
        import onnxruntime as ort

        path = Path(model_path) if model_path is not None else assets.path("smart-turn-v3")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._input_name = self._session.get_inputs()[0].name

    def finished(self, audio: np.ndarray) -> float:
        feats = whisper_log_mel(audio)
        out = self._session.run(None, {self._input_name: feats})
        return float(np.asarray(out[0]).reshape(-1)[0])


class TurnPolicy:
    """Combines Smart Turn on pauses with a configurable silence timeout fallback."""

    def __init__(
        self,
        model: TurnModel,
        wait: str = "normal",
        threshold: float = config.TURN_THRESHOLD,
    ) -> None:
        self._model = model
        wait_s = config.TURN_WAIT_S.get(wait, config.TURN_WAIT_S["normal"])
        self._timeout_ms = int(round(wait_s * 1000.0))
        self._threshold = threshold

    def on_pause(self, ev: Pause) -> bool:
        try:
            prob = float(self._model.finished(ev.audio_tail))
        except Exception as exc:
            log.warning("Turn model failed; falling back to silence timeout: %s", exc)
            return False
        return prob >= self._threshold

    def on_silence(self, ev: Silence) -> bool:
        return ev.ms >= self._timeout_ms
