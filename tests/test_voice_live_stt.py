"""Tests for batch STT adapter and spoken command / backchannel matching."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from pos.voice.live import commands
from pos.voice.live.stt import BatchStt, StreamStt, make_adapter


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


class FakeStreamText:
    def __init__(self, display: str) -> None:
        self.display = display
        self.full = display


class FakeStream:
    def __init__(self, partials: list[str], final_text: str) -> None:
        self._partials = list(partials)
        self._final = final_text
        self._current = ""
        self.finalized = False
        self.reset_count = 0

    def feed(self, pcm: np.ndarray):
        if self._partials:
            self._current = self._partials.pop(0)
        return None

    def text(self) -> FakeStreamText:
        return FakeStreamText(self._current)

    def finalize(self):
        self.finalized = True
        self._current = self._final
        return None

    def reset(self):
        self.reset_count += 1
        self._current = ""


def test_stream_emits_partials():
    fake = FakeStream(["open", "open", "open the file"], "open the file.")
    stt = StreamStt(lambda: fake)
    try:
        assert stt.kind == "stream"
        assert stt.feed(np.zeros(320, dtype=np.float32)) == "open"
        # Unchanged partial should return None.
        assert stt.feed(np.zeros(320, dtype=np.float32)) is None
        assert stt.feed(np.zeros(320, dtype=np.float32)) == "open the file"
    finally:
        stt.close()


def test_stream_finish_turn_returns_final():
    streams: list[FakeStream] = []

    def _factory():
        s = FakeStream(["hello"], "hello world")
        streams.append(s)
        return s

    stt = StreamStt(_factory)
    try:
        stt.feed(np.zeros(320, dtype=np.float32))
        stt.piece(np.zeros(1600, dtype=np.float32))  # no-op for streaming
        assert stt.finish_turn() == "hello world"
        assert streams[0].finalized is True
        # Reset after turn prepares a fresh stream on next feed.
        stt.feed(np.zeros(320, dtype=np.float32))
        assert len(streams) == 2
    finally:
        stt.close()


def test_make_adapter_picks_stream_for_streaming_model():
    model = {
        "id": "moonshine-streaming-tiny",
        "family": "Moonshine Streaming",
        "file": "moonshine.gguf",
        "runtime": "transcribe_cpp",
        "streaming": True,
    }
    adapter = make_adapter(model, {"device": "cpu", "mode": "clean"})
    try:
        assert adapter.kind == "stream"
        assert isinstance(adapter, StreamStt)
    finally:
        adapter.close()


def test_batch_finish_turn_does_not_deadlock_on_concurrent_close():
    import threading

    started = threading.Event()
    release = threading.Event()

    class BlockingRuntime:
        def run(self, model_path, device, pcm16k, language, mode, need_bytes=None):
            started.set()
            release.wait(timeout=2.0)
            return "slow", "CPU", 0.1

    stt = BatchStt(BlockingRuntime(), Path("/tmp/m.gguf"), device="cpu", language="en", mode="clean")
    stt.piece(np.zeros(1600, dtype=np.float32))
    assert started.wait(timeout=2.0)

    result: list[str] = []
    t = threading.Thread(target=lambda: result.append(stt.finish_turn()))
    t.start()
    time.sleep(0.05)
    stt.close()
    release.set()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert result == [""]


def test_batch_transcribe_full_enforces_max_duration_and_closed():
    from pos.voice import runtime as voice_runtime

    rt = FakeRuntime([("trimmed", 0.0)])
    stt = BatchStt(rt, Path("/tmp/m.gguf"), device="cpu", language="en", mode="clean")
    try:
        too_long = np.zeros(int((voice_runtime.MAX_DURATION_SECONDS + 10) * voice_runtime.SAMPLE_RATE), dtype=np.float32)
        assert stt.transcribe_full(too_long) == "trimmed"
        assert rt.calls == [int(voice_runtime.MAX_DURATION_SECONDS * voice_runtime.SAMPLE_RATE)]
    finally:
        stt.close()
    assert stt.transcribe_full(np.zeros(1600, dtype=np.float32)) == ""
