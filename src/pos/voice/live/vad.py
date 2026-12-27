"""Voice Activity Detection (Silero VAD via onnxruntime)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from pos.lazy import np
from pos.voice.live import assets, config


class Vad(Protocol):
    """Computes speech probability in [0, 1] for one 512-sample float32 window."""

    def prob(self, window: np.ndarray) -> float: ...


class SileroVad:
    """Silero VAD ONNX wrapper (supports v5/v6 `state` and v4 `h`/`c` graphs)."""

    def __init__(self, model_path: Path | None = None, sr: int = config.SAMPLE_RATE) -> None:
        import onnxruntime as ort

        path = Path(model_path) if model_path is not None else assets.path("silero-vad")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._sr = np.array(sr, dtype=np.int64)
        self._input_names = {inp.name for inp in self._session.get_inputs()}
        self._uses_state = "state" in self._input_names
        self._context_size = 64 if sr == 16000 else 32
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)
        self._context = np.zeros(self._context_size, dtype=np.float32)

    def prob(self, window: np.ndarray) -> float:
        x = np.asarray(window, dtype=np.float32).reshape(-1)
        if self._uses_state:
            # Silero v5/v6 expects 64-sample context prepended to the 512-sample window.
            chunk = np.concatenate([self._context, x])[np.newaxis, :]
            self._context = x[-self._context_size :].copy()
            feeds = {"input": chunk, "state": self._state, "sr": self._sr}
            out, self._state = self._session.run(None, feeds)
            return float(np.asarray(out).reshape(-1)[0])
        feeds = {"input": x[np.newaxis, :], "sr": self._sr, "h": self._h, "c": self._c}
        out, self._h, self._c = self._session.run(None, feeds)
        return float(np.asarray(out).reshape(-1)[0])
