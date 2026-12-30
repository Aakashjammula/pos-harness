"""Tests for Dexter-1 (protocol 106) real-time pointer integration."""

from __future__ import annotations

import io
import struct
from collections import deque

import pytest
from PIL import Image
from test_desktop_hands import make

from pos.desktop import dexter, guard
from pos.desktop.atspi import DesktopError, Stopped
from pos.desktop.dexter import (
    PROTOCOL_VERSION,
    Actions,
    DexterClient,
    DexterError,
    Lane,
    Rect,
    ServerConfig,
    _py_packb,
    _py_unpackb,
    check_url,
    classify,
    decode,
    pack_config,
    pack_instruction,
    pack_obs,
    pack_session,
    pack_view,
    pack_warmup,
    packb,
    unpackb,
)
from pos.desktop.hands import parse
from pos.desktop.kwin import Window
from pos.desktop.options import Options


# -- Pure-Python msgpack round-trip -------------------------------------------


def test_pure_python_msgpack_roundtrip_all_types():
    payload = {
        "nil": None,
        "t": True,
        "f": False,
        "fixpos": 42,
        "fixneg": -17,
        "u8": 200,
        "u16": 60000,
        "u32": 3_000_000_000,
        "u64": 10_000_000_000_000,
        "i8": -100,
        "i16": -20000,
        "i32": -1_000_000_000,
        "i64": -5_000_000_000_000,
        "flt": 3.141592653589793,
        "short_str": "hello",
        "str8": "a" * 50,
        "str16": "b" * 300,
        "bin8": b"\x00\x01\xff" * 10,
        "bin16": bytes(range(256)) * 2,
        "list": [1, "two", [3, {"four": 4}]],
        "big_list": list(range(20)),
        "big_map": {f"k{i}": i for i in range(20)},
    }
    raw = _py_packb(payload)
    assert isinstance(raw, bytes)
    assert _py_unpackb(raw) == payload
    assert unpackb(packb(payload)) == payload


def test_pure_python_msgpack_unpacks_float32_and_rejects_bad_bytes():
    f32 = struct.pack(">Bf", 0xCA, 1.5)
    assert _py_unpackb(f32) == pytest.approx(1.5)

    for bad in (b"", b"\xc4\x05abc", b"\x01\x02", b"\xc1"):
        with pytest.raises(ValueError):
            _py_unpackb(bad)


# -- URL validation -----------------------------------------------------------


@pytest.mark.parametrize("url", [
    "ws://127.0.0.1:8765/ws",
    "wss://gpu.local:443/ws",
    "  ws://localhost:8765/ws  ",
])
def test_check_url_accepts_valid_urls(url):
    assert check_url(url) == url.strip()


@pytest.mark.parametrize("bad", [
    "",
    "http://127.0.0.1:8765/ws",
    "https://127.0.0.1:8765/ws",
    "ws://user:pass@127.0.0.1:8765/ws",
    "ws://user@127.0.0.1:8765/ws",
    "ws://127.0.0.1:8765/other",
    "ws://127.0.0.1:8765/",
    "ws://127.0.0.1:8765",
    "ws:///ws",
    "ws://127.0.0.1:8765/ws#frag",
])
def test_check_url_rejects_invalid_urls(bad):
    with pytest.raises(DexterError):
        check_url(bad)


# -- Protocol 106 wire codec --------------------------------------------------


def test_protocol_106_encoders_and_decoders():
    assert unpackb(pack_config("pos-1")) == {
        "type": "config",
        "protocol_version": PROTOCOL_VERSION,
        "package_version": "pos-1",
    }
    r = Rect(0, 0, 1000, 1000)
    assert unpackb(pack_view(r, r))["type"] == "view"
    assert unpackb(pack_warmup(b"\xff\xd8")) == {"type": "warmup", "jpeg": b"\xff\xd8"}
    assert unpackb(pack_session("session_begin", "s1")) == {"type": "session_begin", "session_id": "s1"}
    assert unpackb(pack_session("session_end", "s1")) == {"type": "session_end", "session_id": "s1"}
    assert unpackb(pack_instruction("s1", "Click Apply", 7)) == {
        "type": "instruction",
        "session_id": "s1",
        "instruction": "Click Apply",
        "frame_id": 7,
    }
    obs = unpackb(pack_obs("s1", b"jpg", (0.5, 0.5, 0.0, 0.0, 0.0), 8, 1.25, True))
    assert obs["type"] == "obs" and obs["frame_id"] == 8 and obs["request"] is True

    kind, cfg = decode(packb({
        "type": "server_config",
        "protocol_version": 106,
        "control_hz": 10.0,
        "frame_size": [640, 360],
        "button_threshold": 0.6,
        "scroll_threshold": 0.4,
        "scroll_gain": 2.0,
    }))
    assert kind == "server_config"
    assert cfg == ServerConfig(106, 10.0, (640, 360), 0.6, 0.4, 2.0, "")

    assert decode(packb({"type": "view_set", "capture": {"x": 10, "y": 20, "w": 800, "h": 600}})) == (
        "view_set",
        Rect(10, 20, 800, 600),
    )
    assert decode(packb({"type": "view_refused", "reason": "too small"})) == ("view_refused", "too small")
    assert decode(packb({"type": "warmup_done"})) == ("warmup_done", None)
    assert decode(packb({"type": "session_ready", "session_id": "s1"})) == ("session_ready", "s1")
    assert decode(packb({"type": "session_ended", "session_id": "s1"})) == ("session_ended", "s1")
    assert decode(packb({"type": "obs_ack", "session_id": "s1", "frame_id": 4})) == ("obs_ack", ("s1", 4))
    assert decode(packb({"type": "keepalive"})) == ("keepalive", None)

    kind, act = decode(packb({
        "type": "actions",
        "session_id": "s1",
        "frame_id": 5,
        "rows": [[0.2, 0.3, 1.0, 0.0, 0.0]],
        "step_status": "complete",
    }))
    assert kind == "actions"
    assert act == Actions("s1", 5, ((0.2, 0.3, 1.0, 0.0, 0.0),), "complete")


@pytest.mark.parametrize("bad", [
    "not bytes",
    b"\xc1",
    packb([1, 2, 3]),
    packb({"type": 123}),
    packb({"type": "bogus"}),
    packb({"type": "server_config", "protocol_version": 105, "control_hz": 10.0}),
    packb({"type": "server_config", "protocol_version": 106, "control_hz": 0.0}),
    packb({"type": "server_config", "protocol_version": 106, "control_hz": float("nan")}),
    packb({"type": "view_set", "capture": {"x": 0, "y": 0, "w": 0, "h": 10}}),
    packb({"type": "actions", "session_id": "s1", "rows": [[0.1, 0.2]]}),
    packb({"type": "actions", "session_id": "s1", "rows": "bad"}),
    packb({"type": "actions", "session_id": "s1", "rows": [], "step_status": 42}),
])
def test_decode_rejects_malformed_payloads(bad):
    with pytest.raises(DexterError):
        decode(bad)  # type: ignore[arg-type]


# -- Gesture classification & Lane mapping ------------------------------------


def test_classify_move_click_double_right_drag_and_scroll():
    lane = Lane(Rect(0, 0, 1000, 1000), (512, 512))

    # Pure move
    gestures, held = classify([(0.2, 0.3, 0.0, 0.0, 0.0), (0.4, 0.5, 0.0, 0.0, 0.0)], None, 0.5, 0.5, 1.0)
    assert held is None and [lane.to_step(g) for g in gestures] == ["move 400 500"]

    # Single click
    gestures, held = classify([(0.5, 0.25, 1.0, 0.0, 0.0), (0.5, 0.25, 0.0, 0.0, 0.0)], None, 0.5, 0.5, 1.0)
    assert held is None and [lane.to_step(g) for g in gestures] == ["click 500 250"]

    # Double click (two quick clicks at same spot)
    gestures, held = classify([
        (0.5, 0.5, 1.0, 0.0, 0.0),
        (0.5, 0.5, 0.0, 0.0, 0.0),
        (0.505, 0.5, 1.0, 0.0, 0.0),
        (0.505, 0.5, 0.0, 0.0, 0.0),
    ], None, 0.5, 0.5, 1.0)
    assert held is None and [lane.to_step(g) for g in gestures] == ["double 505 500"]

    # Right click
    gestures, held = classify([(0.3, 0.7, 0.0, 1.0, 0.0), (0.3, 0.7, 0.0, 0.0, 0.0)], None, 0.5, 0.5, 1.0)
    assert held is None and [lane.to_step(g) for g in gestures] == ["right 300 700"]

    # Hold across chunk boundary -> drag on release
    g1, held = classify([(0.1, 0.2, 1.0, 0.0, 0.0), (0.3, 0.4, 1.0, 0.0, 0.0)], None, 0.5, 0.5, 1.0)
    assert g1 == [] and held == (0.1, 0.2)
    g2, held = classify([(0.6, 0.8, 0.0, 0.0, 0.0)], held, 0.5, 0.5, 1.0)
    assert held is None and [lane.to_step(g) for g in g2] == ["drag 100 200 600 800"]

    # Scroll up and down
    gestures, held = classify([
        (0.5, 0.5, 0.0, 0.0, -2.0),
        (0.5, 0.5, 0.0, 0.0, -1.0),
        (0.5, 0.5, 0.0, 0.0, 1.5),
    ], None, 0.5, 0.5, 2.0)
    assert held is None and [lane.to_step(g) for g in gestures] == ["scroll down 6 500 500", "scroll up 3 500 500"]


def test_lane_subrect_mapping():
    lane = Lane(Rect(200, 100, 600, 400), (256, 256))
    assert lane.to_grid(0.5, 0.5) == (500, 300)
    assert lane.to_grid(0.0, 1.0) == (200, 500)


# -- End-to-end Hands.do("firefox", "aim ...") with fake in-memory WebSocket --


class FakeDexterWS:
    """In-memory Dexter-1 protocol 106 server speaking over packb/unpackb."""

    def __init__(self, action_batches: list[tuple[list[list[float]], str | None]], *, fail_on_obs: bool = False) -> None:
        self._batches = deque(action_batches)
        self._inbox: deque[bytes] = deque()
        self.received: list[dict] = []
        self.obs_jpegs: list[bytes] = []
        self.closed = False
        self._fail_on_obs = fail_on_obs

    def send(self, data: bytes) -> None:
        msg = unpackb(data)
        self.received.append(msg)
        kind = msg["type"]
        if kind == "config":
            self._inbox.append(packb({
                "type": "server_config",
                "protocol_version": 106,
                "control_hz": 20.0,
                "frame_size": [100, 100],
            }))
        elif kind == "view":
            self._inbox.append(packb({"type": "view_set", "capture": msg["wanted"]}))
        elif kind == "warmup":
            self._inbox.append(packb({"type": "warmup_done"}))
        elif kind == "session_begin":
            self._inbox.append(packb({"type": "session_ready", "session_id": msg["session_id"]}))
        elif kind == "obs":
            self.obs_jpegs.append(msg["jpeg"])
            if self._fail_on_obs:
                return
            self._inbox.append(packb({"type": "obs_ack", "session_id": msg["session_id"], "frame_id": msg["frame_id"]}))
            if self._batches:
                rows, status = self._batches.popleft()
                self._inbox.append(packb({
                    "type": "actions",
                    "session_id": msg["session_id"],
                    "frame_id": msg["frame_id"],
                    "rows": rows,
                    "step_status": status,
                }))
        elif kind == "session_end":
            self._inbox.append(packb({"type": "session_ended", "session_id": msg["session_id"]}))

    def recv(self, timeout: float | None = None) -> bytes:
        if not self._inbox:
            raise TimeoutError
        return self._inbox.popleft()

    def close(self) -> None:
        self.closed = True


def test_parse_aim_and_error_when_unset():
    assert parse("aim Click Apply")[0].verb == "aim"
    assert parse('aim "Click Apply"')[0].text == "Click Apply"
    with pytest.raises(DesktopError, match="aim needs an instruction"):
        parse("aim")

    h, screen, _ = make(Window("Settings — Firefox", "firefox", 10))
    _, said = h.do("firefox", "aim Click Apply")
    assert "No Dexter pointer server is configured" in said
    assert screen.did == []


def test_hands_do_aim_end_to_end_masks_private_windows(monkeypatch):
    fake_ws = FakeDexterWS([
        ([[0.5, 0.4, 1.0, 0.0, 0.0], [0.5, 0.4, 0.0, 0.0, 0.0]], "complete"),
    ])
    connected = {}

    def fake_connect(url, **kwargs):
        connected["url"] = url
        connected["kwargs"] = kwargs
        return fake_ws

    orig_init = DexterClient.__init__
    monkeypatch.setattr(
        DexterClient,
        "__init__",
        lambda self, url, **kw: orig_init(self, url, connect=fake_connect, **kw),
    )

    h, screen, kwin = make(Window("Settings — Firefox", "firefox", 10))
    h.options = Options(dexter_url="ws://127.0.0.1:8765/ws")
    # White screen with a private KeePassXC window covering the left half (x in [0, 500])
    screen.latest = lambda: Image.new("RGB", (100, 100), "white")
    kwin.stack = [
        ("Settings — Firefox", "firefox", (0, 0, 1000, 1000), True),
        ("Passwords", "org.keepassxc.KeePassXC", (0, 0, 500, 1000), True),
    ]

    # look() advertises Dexter when configured, but not on close-ups
    assert "Dexter pointer is on" in h.look()[1]
    assert "Dexter pointer is on" not in h.look("100 100 500 500")[1]

    _, said = h.do("firefox", "aim Click Apply")
    assert connected["url"] == "ws://127.0.0.1:8765/ws"
    assert "Dexter (complete): 1 action (1 press, 0 scrolls)" in said
    assert ("move", 0.5, 0.4) in screen.did
    assert ("button", "left", True) in screen.did
    assert ("button", "left", False) in screen.did
    assert fake_ws.closed
    assert any(m["type"] == "session_end" for m in fake_ws.received)

    # Verify the JPEG sent to Dexter had the private left half masked to black!
    assert fake_ws.obs_jpegs
    sent_img = Image.open(io.BytesIO(fake_ws.obs_jpegs[0]))
    left_px = sent_img.getpixel((20, 50))
    right_px = sent_img.getpixel((80, 50))
    assert max(left_px) < 15  # blacked out (allowing minor JPEG compression noise)
    assert min(right_px) > 235  # visible white right half


def test_hands_do_aim_respects_stop_check(monkeypatch):
    fake_ws = FakeDexterWS([
        ([[0.2, 0.2, 0.0, 0.0, 0.0]], None),
        ([[0.3, 0.3, 0.0, 0.0, 0.0]], None),
    ])
    orig_init = DexterClient.__init__
    monkeypatch.setattr(
        DexterClient,
        "__init__",
        lambda self, url, **kw: orig_init(self, url, connect=lambda _u, **_k: fake_ws, **kw),
    )

    h, _, _ = make(Window("Settings — Firefox", "firefox", 10))
    h.options = Options(dexter_url="ws://127.0.0.1:8765/ws")
    checks = []

    def stop_soon():
        checks.append(1)
        if len(checks) >= 4:
            raise Stopped

    h.desktop.bus.check = stop_soon
    with pytest.raises(Stopped):
        h.do("firefox", "aim Click Apply")
    assert fake_ws.closed
    assert any(m["type"] == "session_end" for m in fake_ws.received)
