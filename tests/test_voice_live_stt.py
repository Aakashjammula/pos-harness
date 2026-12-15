"""Tests for batch STT adapter and spoken command / backchannel matching."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from pos.voice.live import commands
from pos.voice.live.stt import BatchStt, make_adapter


class FakeRuntime:
    def __init__(self, responses: list[tuple[str, float]]) -> None:
        self._responses = list(responses)
        self.calls: list[int] = []

    def run(
        self,
        model_path: Path,
        device: str,
        pcm16k: np.ndarray,
        language: str | None,
        mode: str,
        need_bytes: int | None = None,
    ) -> tuple[str, str, float]:
        self.calls.append(len(pcm16k))
        text, delay = self._responses.pop(0)
        if delay > 0:
            time.sleep(delay)
        return text, "CPU", delay


def test_batch_joins_pieces_in_order():
    rt = FakeRuntime([("open the", 0.0), ("parser file", 0.0)])
    stt = BatchStt(rt, Path("/tmp/m.gguf"), device="cpu", language="en", mode="clean")
    try:
        stt.piece(np.zeros(1600, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))
        assert stt.finish_turn() == "open the parser file"
    finally:
        stt.close()


def test_batch_keeps_order_with_slow_worker():
    rt = FakeRuntime([("one", 0.2), ("two", 0.0)])
    stt = BatchStt(rt, Path("/tmp/m.gguf"), device="cpu", language="en", mode="clean")
    try:
        stt.piece(np.zeros(1600, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))
        assert stt.finish_turn() == "one two"
    finally:
        stt.close()


def test_segment_callback_per_piece():
    seen: list[str] = []
    rt = FakeRuntime([("hello", 0.0), ("world", 0.0)])
    stt = BatchStt(
        rt,
        Path("/tmp/m.gguf"),
        device="cpu",
        language="en",
        mode="clean",
        on_piece_text=seen.append,
    )
    try:
        stt.piece(np.zeros(1600, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))
        assert stt.finish_turn() == "hello world"
        assert seen == ["hello", "world"]
    finally:
        stt.close()


def test_empty_piece_text_skipped():
    seen: list[str] = []
    rt = FakeRuntime([("   ", 0.0), ("actual words", 0.0), ("", 0.0)])
    stt = BatchStt(
        rt,
        Path("/tmp/m.gguf"),
        device="cpu",
        language="en",
        mode="clean",
        on_piece_text=seen.append,
    )
    try:
        stt.piece(np.zeros(1600, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))
        assert stt.finish_turn() == "actual words"
        assert seen == ["actual words"]
    finally:
        stt.close()


def test_make_adapter_returns_batch_for_non_streaming():
    model = {
        "id": "cohere",
        "file": "cohere.gguf",
        "runtime": "transcribe_cpp",
        "streaming": False,
    }
    adapter = make_adapter(model, {"device": "cpu", "mode": "clean"})
    try:
        assert adapter.kind == "batch"
        assert isinstance(adapter, BatchStt)
    finally:
        adapter.close()


def test_short_stop_is_command():
    assert commands.match("Stop.") == "stop"
    assert commands.match("cancel!") == "stop"
    assert commands.match("stop listening") == "stop_listening"
    assert commands.match("Stop listening.") == "stop_listening"
    assert commands.match("stop the server and restart it") is None


def test_yes_no():
    assert commands.match("yes") == "yes"
    assert commands.match("Yeah!") == "yes"
    assert commands.match("approve") == "yes"
    assert commands.match("Go ahead.") == "yes"
    assert commands.match("no") == "no"
    assert commands.match("deny") == "no"
    assert commands.match("Don't.") == "no"
    assert commands.match("yes please run the tests right now") is None


def test_backchannel():
    for phrase in ("mm-hm", "mhm", "uh-huh", "yeah", "okay", "ok", "right", "sure", "Okay."):
        assert commands.is_backchannel(phrase) is True
    assert commands.is_backchannel("yeah wait use the other file") is False
    assert commands.is_backchannel("open parser.py") is False
