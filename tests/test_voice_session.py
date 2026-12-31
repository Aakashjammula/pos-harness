"""Tests for Listener and /voice/session WebSocket protocol."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pos import routes_voice_session
from pos.app import app
from pos.voice.live import config
from pos.voice.live.listener import Listener
from pos.voice.live.segmenter import Segmenter
from pos.voice.live.stt import BatchStt
from pos.voice.live.turn import TurnPolicy


class FakeVad:
    def __init__(self, probs: list[float], default: float = 0.0) -> None:
        self._probs = list(probs)
        self._default = default

    def prob(self, window: np.ndarray) -> float:
        return self._probs.pop(0) if self._probs else self._default


class FakeTurnModel:
    def __init__(self, prob: float = 0.9) -> None:
        self._prob = prob

    def finished(self, audio: np.ndarray) -> float:
        return self._prob


class FakeRuntime:
    def __init__(self, texts: list[str]) -> None:
        self._texts = list(texts)

    def run(self, model_path, device, pcm16k, language, mode, need_bytes=None):
        text = self._texts.pop(0) if self._texts else ""
        return text, "CPU", 0.01


def _pcm_frame(samples: int = config.FRAME_SAMPLES) -> bytes:
    return np.zeros(samples, dtype=np.int16).tobytes()


def _speech_and_pause_probs() -> list[float]:
    # 4 windows pre-roll + 15 windows speech (480 ms) + 12 windows silence (384 ms)
    return [0.0] * 4 + [0.9] * 15 + [0.0] * 12


def _make_fake_listener_factory(probs: list[float], texts: list[str], *, turn_prob: float = 0.9, tracker: dict | None = None):
    def _factory(start_msg: dict, emit):
        vad = FakeVad(probs)
        seg = Segmenter(vad)
        policy = TurnPolicy(FakeTurnModel(turn_prob), wait=str(start_msg.get("wait") or "normal"))
        stt = BatchStt(FakeRuntime(texts), model_path=None, device="cpu", language="en", mode="clean")  # type: ignore[arg-type]
        listener = Listener(seg, policy, stt, emit)
        if tracker is not None:
            import threading

            tracker["closed_ev"] = threading.Event()
            orig_close = listener.close

            def _wrapped_close():
                orig_close()
                tracker["closed"] = True
                tracker["closed_ev"].set()

            listener.close = _wrapped_close  # type: ignore[method-assign]
            tracker["stt"] = stt
        return listener, {"stt_kind": stt.kind, "model": "fake-stt"}

    return _factory


def _drain_until(ws, stop_types: set[str], max_msgs: int = 30) -> list[dict]:
    got: list[dict] = []
    for _ in range(max_msgs):
        msg = ws.receive_json()
        got.append(msg)
        if msg.get("type") in stop_types:
            break
    return got


def test_rejects_disallowed_origin():
    client = TestClient(app)
    with pytest.raises(Exception):
        with client.websocket_connect("/voice/session", headers={"origin": "https://evil.example"}):
            pass


def test_turn_flow(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["open the parser"]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        ready = ws.receive_json()
        assert ready == {"type": "ready", "stt_kind": "batch", "model": "fake-stt"}

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())

        events = _drain_until(ws, {"turn"})
        types = [e["type"] for e in events]
        assert "speech_start" in types
        assert "segment" in types
        turn = next(e for e in events if e["type"] == "turn")
        assert turn["text"] == "open the parser"
        assert isinstance(turn.get("speech_end_ms"), int) and turn["speech_end_ms"] >= 0
        ws.send_json({"type": "end"})


def test_command_while_busy_is_immediate(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["Stop."]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "busy", "on": True})

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())

        events = _drain_until(ws, {"command"})
        assert {"type": "command", "name": "stop"} in events
        assert not any(e["type"] == "turn" for e in events)
        ws.send_json({"type": "end"})


def test_echo_words_are_ignored_while_speaking(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["forty tests pass"]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "speaking", "on": True, "text": "all forty tests pass"})

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())
        ws.send_json({"type": "end"})

        events = []
        while True:
            try:
                events.append(ws.receive_json())
            except Exception:
                break

        assert not any(e["type"] == "barge_in" for e in events)
        assert not any(e["type"] == "turn" for e in events)


def test_real_barge_in(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["wait, use the other file"]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "speaking", "on": True, "text": "all forty tests pass"})

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())

        events = _drain_until(ws, {"turn"})
        types = [e["type"] for e in events]
        assert "barge_in" in types
        assert "turn" in types
        assert types.index("barge_in") < types.index("turn")
        turn = next(e for e in events if e["type"] == "turn")
        assert turn["text"] == "wait, use the other file"
        assert isinstance(turn.get("speech_end_ms"), int) and turn["speech_end_ms"] >= 0
        ws.send_json({"type": "end"})


def test_yeah_backchannel_does_not_interrupt_while_speaking(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["Yeah."]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "speaking", "on": True, "text": "all forty tests pass"})

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())
        ws.send_json({"type": "end"})

        events = []
        while True:
            try:
                events.append(ws.receive_json())
            except Exception:
                break

        assert not any(e["type"] == "barge_in" for e in events)
        assert not any(e["type"] == "command" for e in events)
        assert not any(e["type"] == "turn" for e in events)


def test_stop_command_interrupts_while_speaking(monkeypatch: pytest.MonkeyPatch):
    probs = _speech_and_pause_probs()
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory(probs, ["Stop."]),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "speaking", "on": True, "text": "all forty tests pass"})

        total_frames = (len(probs) * config.VAD_WINDOW_SAMPLES) // config.FRAME_SAMPLES + 2
        for _ in range(total_frames):
            ws.send_bytes(_pcm_frame())

        events = _drain_until(ws, {"command"})
        assert {"type": "command", "name": "stop"} in events
        ws.send_json({"type": "end"})


def test_stop_command_triggers_early_barge_in_before_barge_min_ms():
    emitted: list[dict] = []

    class StubSegmenter:
        speech_ms = 50.0  # well below config.BARGE_MIN_MS (250 ms)

    class StubStt:
        kind = "stream"

        def feed(self, arr):
            return None

        def piece(self, audio):
            pass

        def finish_turn(self):
            return ""

        def close(self):
            pass

    listener = Listener(StubSegmenter(), TurnPolicy(FakeTurnModel()), StubStt(), emitted.append)  # type: ignore[arg-type]
    listener.set_speaking(True, "all forty tests pass")

    # Non-command novel speech below BARGE_MIN_MS does not trigger early barge-in.
    listener._maybe_early_barge_in("wait use the other file")
    assert emitted == []

    # "stop" triggers early barge-in immediately even when speech_ms < BARGE_MIN_MS.
    listener._maybe_early_barge_in("Stop.")
    assert emitted == [{"type": "barge_in"}]

    # Reset speaking state and verify "stop listening" also triggers immediately.
    emitted.clear()
    listener.set_speaking(False)
    listener.set_speaking(True, "all forty tests pass")
    listener._maybe_early_barge_in("stop listening")
    assert emitted == [{"type": "barge_in"}]

    # Once speech_ms >= BARGE_MIN_MS (250 ms), novel non-command speech triggers early barge-in.
    emitted.clear()
    listener.set_speaking(False)
    listener.set_speaking(True, "all forty tests pass")
    listener._segmenter.speech_ms = float(config.BARGE_MIN_MS)  # type: ignore[attr-defined]
    listener._maybe_early_barge_in("wait use the other file")
    assert emitted == [{"type": "barge_in"}]


def test_bad_frame_and_disconnect(monkeypatch: pytest.MonkeyPatch):
    tracker: dict = {"closed": False}
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory([0.0] * 10, [], tracker=tracker),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x01\x02\x03")  # odd length
        err = ws.receive_json()
        assert err["type"] == "error"
        assert err.get("message")
    assert tracker["closed_ev"].wait(timeout=2.0) is True
    assert tracker["closed"] is True
    assert tracker["stt"]._worker.is_alive() is False


def test_rejects_cross_site_sec_fetch_site():
    client = TestClient(app)
    with pytest.raises(Exception):
        with client.websocket_connect("/voice/session", headers={"sec-fetch-site": "cross-site"}):
            pass


def test_rejects_oversized_binary_and_text_frames(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        routes_voice_session,
        "make_listener",
        _make_fake_listener_factory([0.0] * 10, []),
    )
    client = TestClient(app)
    with client.websocket_connect("/voice/session") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x00" * (routes_voice_session.MAX_AUDIO_FRAME_BYTES + 2))
        err1 = ws.receive_json()
        assert err1["type"] == "error" and "too large" in err1["message"].lower()

        ws.send_text("x" * (routes_voice_session.MAX_TEXT_FRAME_BYTES + 1))
        err2 = ws.receive_json()
        assert err2["type"] == "error" and "too large" in err2["message"].lower()
        ws.send_json({"type": "end"})


def test_multi_piece_turn_resets_stt_before_transcribe_full():
    calls: list[str] = []
    emitted: list[dict] = []

    class StubSeg:
        last_speech_at = None

        def turn_audio(self):
            return np.ones(1600, dtype=np.float32)

        def new_turn(self):
            calls.append("new_turn")

    class StubStt:
        kind = "batch"
        piece_count = 2

        def reset(self):
            calls.append("reset")

        def finish_turn(self):
            calls.append("finish_turn")
            return "discarded"

        def transcribe_full(self, audio):
            calls.append("transcribe_full")
            return "full transcript"

        def close(self):
            pass

    listener = Listener(StubSeg(), TurnPolicy(FakeTurnModel()), StubStt(), emitted.append)  # type: ignore[arg-type]
    listener._finish_turn()
    assert calls == ["reset", "transcribe_full", "new_turn"]
    assert any(e["type"] == "turn" and e["text"] == "full transcript" for e in emitted)
