"""Self-contained TinyASR LiteRT inference engine (Apache-2.0).

Adapted from litert-community/TinyASR (TelegramMessenger/TinyASR Zipformer-RNNT).
Runs 100% locally on CPU via `ai-edge-litert` + `numpy`, with zero network calls.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

RATE = 16000
TAIL = 12800  # trailing silence so the final word flushes
STEP = 0.04  # seconds per output step
ENDS = tuple(".?!。？！…।؟۔։።॥།᙮܀")
NO_SPACES = {"ja", "zh", "yue", "th", "lo", "my", "km"}


def _mel_filters() -> np.ndarray:
    def mel(f: Any) -> Any:
        return 1127.0 * np.log1p(f / 700.0)

    edges = np.linspace(mel(20.0), mel(7600.0), 82)
    bins = mel(np.arange(257) * RATE / 512)
    out = np.zeros((257, 80), np.float32)
    for j in range(80):
        left, centre, right = edges[j : j + 3]
        inside = (bins > left) & (bins < right)
        out[inside, j] = np.where(
            bins <= centre,
            (bins - left) / (centre - left),
            (right - bins) / (right - centre),
        )[inside]
    out[256] = 0
    return out


_FILTERS = _mel_filters()
_WINDOW = ((0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85).astype(np.float32)


def _log_mel(x: np.ndarray) -> np.ndarray:
    n = (len(x) + 80) // 160
    padded = np.pad(x, (120, 280), mode="symmetric")
    f = np.lib.stride_tricks.sliding_window_view(padded, 400)[::160][:n].astype(np.float32)
    f = f - f.mean(1, keepdims=True)
    f[:, 1:] -= 0.97 * f[:, :-1].copy()
    f[:, 0] *= 0.03
    spec = np.fft.rfft(f * _WINDOW, 512)
    power = spec.real * spec.real + spec.imag * spec.imag
    return np.log(np.maximum(power.astype(np.float32) @ _FILTERS, np.finfo(np.float32).eps))


def _top_k(arr: np.ndarray, k: int) -> np.ndarray:
    n = arr.size
    if k >= n:
        return np.argsort(-arr)
    idx = np.argpartition(-arr, k - 1)[:k]
    return idx[np.argsort(-arr[idx])]


def _log_softmax(x: np.ndarray) -> np.ndarray:
    x = x - x.max()
    return x - np.log(np.exp(x).sum())


def _quietest(x: np.ndarray, a: float, b: float) -> tuple[float, float]:
    i, j = round(a * RATE), round(max(b, a + 0.2) * RATE)
    power = np.convolve(x[i:j] ** 2, np.ones(3200, np.float32) / 3200, "valid")[::160]
    return (float(power.min()), a + int(power.argmin()) / 100 + 0.1) if len(power) else (1.0, a)


class _Net:
    def __init__(self, path: str, key: str = "serving_default") -> None:
        from ai_edge_litert.interpreter import Interpreter  # type: ignore[import-not-found]

        self.run = Interpreter(path, num_threads=1).get_signature_runner(key)
        ins = self.run.get_input_details()
        self.names = sorted(ins)
        self.shapes = [tuple(ins[k]["shape"]) for k in self.names]
        self.results = sorted(self.run.get_output_details())

    def __call__(self, *xs: Any) -> list[np.ndarray]:
        out = self.run(**dict(zip(self.names, xs)))
        return [out[k] for k in self.results]


class _CpuEncoder:
    def __init__(self, folder: Path, threads: int) -> None:
        from ai_edge_litert.interpreter import Interpreter  # type: ignore[import-not-found]

        self.vm = Interpreter(str(folder / "encoder_int4.tflite"), num_threads=threads)
        self.runs = {k: self.vm.get_signature_runner(k) for k in self.vm.get_signature_list()}

    def __call__(self, key: str, features: np.ndarray, mask: np.ndarray, language: np.ndarray) -> np.ndarray:
        return self.runs[key](args_0=features, args_1=mask, args_2=language)["output_0"]


class TinyAsrModel:
    WINDOWS = {"encode_5s": 248, "encode_10s": 496, "encode_20s": 1000}

    def __init__(self, folder: Path, threads: int = 4) -> None:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        self.runtime, self.text = config["runtime_config"], config["text_config"]
        self.pieces: list[str] = json.loads((folder / "tokens.json").read_text(encoding="utf-8"))
        self.languages: list[str] = [self.text[f"lang.{i}"] for i in range(self.runtime["n_langs"])]
        self.encoder = _CpuEncoder(folder, threads)
        self.allowed: dict[int, np.ndarray] = {}
        self._one_hot: dict[int, np.ndarray] = {}
        self.decoder = _Net(str(folder / "decoder.tflite"))
        self.joiner = _Net(str(folder / "joiner.tflite"))
        self.joiner4 = _Net(str(folder / "joiner.tflite"), "four")
        for net in (self.joiner, self.joiner4):
            details = net.run.get_output_details()
            net.results.sort(key=lambda k: -details[k]["shape"][1])

    def _encode(self, x: np.ndarray, language: np.ndarray) -> np.ndarray:
        x = np.concatenate((x, np.zeros(TAIL, np.float32)))
        x = np.pad(x, (0, -(len(x) + 80 - 1120) % 2560))
        f = _log_mel(x)
        used = (len(f) - 7) // 2
        key, steps = next((k, n) for k, n in self.WINDOWS.items() if n >= used)
        f = np.pad(f, ((0, 2 * (steps - used)), (0, 0)), constant_values=-15.9424)
        mask = (np.arange(steps) < used).astype(np.float32)
        return self.encoder(key, f[None], mask[None], language)[0, : used // 2]

    def _allowed(self, k: int) -> np.ndarray:
        c, block = self.runtime, self.runtime["lang_size"]
        end = c["shared"] + (block if c.get("first_block_all", 1) or k == 0 else 0)
        own = range(c["shared"] + k * block, c["shared"] + (k + 1) * block) if k else ()
        letters = [set(self.text.get(f"lang.{j}.own", "")) for j in range(c["n_langs"])]
        others = set().union(*letters) - letters[k]
        rows = max(d["shape"][1] for d in self.joiner.run.get_output_details().values())
        return np.array([i for i in (*range(end), *own) if i < rows and not set(self.pieces[i]) & others])

    def _tokens(self, x: np.ndarray, language: str, beam: int = 4) -> list[tuple[int, int]]:
        k = self.languages.index(language)
        if k not in self.allowed:
            self.allowed[k] = self._allowed(k)
        if k not in self._one_hot:
            self._one_hot[k] = np.eye(16, dtype=np.float32)[[k]]
        one = self._one_hot[k]
        return self._search(self._encode(x, one), one, self.allowed[k], beam)

    def _join(self, frame: np.ndarray, states: list[np.ndarray]) -> list[list[np.ndarray]]:
        if len(states) == 1:
            return [self.joiner(frame, states[0])]
        out: list[list[np.ndarray]] = []
        for i in range(0, len(states), 4):
            part = states[i : i + 4]
            rows = self.joiner4(np.repeat(frame, 4, 0), np.concatenate(part + [part[0]] * (4 - len(part))))
            out += [[a[r : r + 1] for a in rows] for r in range(len(part))]
        return out

    def _search(self, encoded: np.ndarray, one: np.ndarray, allowed: np.ndarray, beam: int) -> list[tuple[int, int]]:
        size, last = self.runtime["context"], len(encoded)
        memory = tuple(np.zeros(s, np.float32) for s in self.decoder.shapes[2:])
        states: dict[tuple[tuple[int, int], ...], list[np.ndarray]] = {
            (): self.decoder(np.zeros((1, size), np.int32), one, *memory)
        }

        def state(text: tuple[tuple[int, int], ...]) -> list[np.ndarray]:
            if text not in states:
                history = [0] * size + [p for p, _ in text]
                states[text] = self.decoder(np.array([history[-size:]], np.int32), one, *state(text[:-1])[1:])
            return states[text]

        def put(place: dict[Any, Any], text: tuple[tuple[int, int], ...], score: float) -> None:
            key = tuple(p for p, _ in text)
            old = place.get(key)
            place[key] = (old[0], float(np.logaddexp(old[1], score))) if old else (text, score)

        no_steps = np.array([-np.inf, 0.0], dtype=np.float32)
        waiting: list[dict[Any, Any] | None] = [{} for _ in range(last)]
        done: dict[Any, Any] = {}
        if last and waiting[0] is not None:
            put(waiting[0], (), 0.0)
        for i, now in enumerate(waiting):
            waiting[i] = None
            if not now:
                continue
            for _ in range(6):
                stay: dict[Any, Any] = {}
                candidates = sorted(now.values(), key=lambda c: -c[1])[:beam]
                answers = self._join(encoded[i : i + 1], [state(text)[0] for text, _ in candidates]) if candidates else []
                for (text, score), out in zip(candidates, answers):
                    pieces = _log_softmax(out[0][0, allowed])
                    steps = _log_softmax(out[1][0]) if len(out) > 1 else no_steps
                    best = _top_k(pieces, beam)
                    total = pieces[best][:, None] + steps[None]
                    total[allowed[best] == 0, 0] = -np.inf
                    for c in _top_k(total.ravel(), beam):
                        a, d = divmod(int(c), len(steps))
                        if total[a, d] == -np.inf:
                            continue
                        piece = int(allowed[best[a]])
                        target = stay if d == 0 else (waiting[i + d] if i + d < last else done)
                        if target is not None:
                            put(target, text + ((piece, i),) if piece else text, score + float(total[a, d]))
                now = stay
                if not now:
                    break
            for text, score in now.values():
                target = waiting[i + 1] if i + 1 < last else done
                if target is not None:
                    put(target, text, score)
        return list(max(done.values(), key=lambda c: c[1])[0]) if done else []

    def _words(self, x: np.ndarray, language: str, start: float = 0.0) -> list[list[Any]]:
        out: list[list[Any]] = []
        single = language.split("-")[0] in NO_SPACES
        for piece, i in self._tokens(x, language):
            if piece == 12:
                continue
            s, t = self.pieces[piece].replace("▁", " "), start + i * STEP
            if not out or s.startswith(" ") or (single and s.strip(".,?!。、？！…")):
                out.append([s, t, t + 2 * STEP])
            else:
                out[-1][0] += s
                out[-1][2] = t + 2 * STEP
        return out

    def transcribe(self, x: np.ndarray, language: str = "en") -> str:
        x = np.asarray(x, dtype=np.float32)
        if len(x) > 125 * RATE:
            x = x[: 125 * RATE]
        x = np.nan_to_num(x, copy=not x.flags.writeable)
        lang = language if language in self.languages else self.languages[0]
        at, line, end = 0.0, [], len(x) / RATE
        parts: list[str] = []
        while at < end:
            first = max(0.0, at - 0.5)
            words = self._words(x[round(first * RATE) : round((first + 19) * RATE)], lang, first)
            words = [w for w in words if not at or w[1] >= at - 0.12]
            cut = first + 19
            if cut < end and len(words) > 1:
                starts = [w[1] for w in words] + ([cut] if cut - words[-1][2] > 0.5 else [])
                places = [j for j in range(1, len(starts)) if words[j - 1][0].rstrip().endswith(ENDS) and starts[j] > at + 5][-1:]
                places = places or [j for j in range(1, len(starts)) if starts[j] > at + 9] or [len(words) - 1]
                _, cut, j = min((*_quietest(x, words[j - 1][2], starts[j]), j) for j in places)
                words = words[:j]
            at = cut
            for w in words:
                line.append(w)
                if w[0].rstrip().endswith(ENDS):
                    parts.append("".join(a[0] for a in line).strip())
                    line = []
        if line:
            parts.append("".join(a[0] for a in line).strip())
        return " ".join(p for p in parts if p).strip()
