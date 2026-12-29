"""Tests for optional NVIDIA NitroGen local HTTP game-playing client and Hands integration."""

from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image
from test_desktop_hands import make

from pos.desktop import guard
from pos.desktop.atspi import DesktopError
from pos.desktop.hands import KEYS, NITROGEN_REST, parse
from pos.desktop.kwin import Window
from pos.desktop.nitrogen import (
    BTN_DPAD_DOWN,
    BTN_DPAD_LEFT,
    BTN_DPAD_RIGHT,
    BTN_DPAD_UP,
    BTN_EAST,
    BTN_SOUTH,
    NitroGenClient,
    NitroGenError,
    check_url,
    pick_keys,
)
from pos.desktop.options import Options


def _btns(**active: float) -> list[float]:
    row = [0.0] * 21
    for idx, val in active.items():
        row[int(idx)] = val
    return row


# -- check_url ----------------------------------------------------------------


def test_check_url_accepts_valid_http_and_https():
    assert check_url("  http://127.0.0.1:5556  ") == "http://127.0.0.1:5556"
    assert check_url("https://gpu.local:8443/nitrogen") == "https://gpu.local:8443/nitrogen"


@pytest.mark.parametrize("bad", [
    "",
    "   ",
    "ws://127.0.0.1:5556",
    "ftp://127.0.0.1:5556",
    "http://",
    "http:///predict",
    "http://user:pass@127.0.0.1:5556",
    "http://user@127.0.0.1:5556",
    "http://127.0.0.1:5556#frag",
    "http://127.0.0.1:5556/" + "a" * 200,
])
def test_check_url_rejects_invalid(bad):
    with pytest.raises(NitroGenError):
        check_url(bad)


# -- pick_keys ----------------------------------------------------------------


def test_pick_keys_from_j_left():
    assert pick_keys({"j_left": [[-0.8, 0.0]], "buttons": []}) == ["Left"]
    assert pick_keys({"j_left": [[0.7, 0.0]], "buttons": []}) == ["Right"]
    assert pick_keys({"j_left": [[0.0, 0.9]], "buttons": []}) == ["Up"]
    assert pick_keys({"j_left": [[0.0, -0.6]], "buttons": []}) == ["Down"]
    assert pick_keys({"j_left": [[0.6, 0.8]], "buttons": []}) == ["Right", "Up"]
    assert pick_keys({"j_left": [[0.2, -0.3]], "buttons": []}) == []


def test_pick_keys_from_buttons():
    assert pick_keys({"buttons": [_btns(**{str(BTN_DPAD_LEFT): 0.9})]}) == ["Left"]
    assert pick_keys({"buttons": [_btns(**{str(BTN_DPAD_RIGHT): 0.9})]}) == ["Right"]
    assert pick_keys({"buttons": [_btns(**{str(BTN_DPAD_UP): 0.9})]}) == ["Up"]
    assert pick_keys({"buttons": [_btns(**{str(BTN_DPAD_DOWN): 0.9})]}) == ["Down"]
    assert pick_keys({"buttons": [_btns(**{str(BTN_SOUTH): 0.95})]}) == ["Up"]
    assert pick_keys({"buttons": [_btns(**{str(BTN_EAST): 0.95})]}) == ["Down"]
    # Deduplicated when both joystick and button trigger the same direction
    assert pick_keys({"j_left": [[-0.9, 0.9]], "buttons": [_btns(**{str(BTN_DPAD_LEFT): 0.8, str(BTN_SOUTH): 0.8})]}) == ["Left", "Up"]


def test_pick_keys_resolves_opposites_by_magnitude():
    # Left (0.9) beats Right (0.6); Down (0.85) beats Up (0.5)
    pred = {
        "j_left": [[-0.9, 0.5], [0.6, -0.85]],
        "buttons": [],
    }
    assert pick_keys(pred) == ["Left", "Down"]

    # Equal opposite magnitudes cancel out cleanly
    assert pick_keys({"j_left": [[-0.7, 0.0], [0.7, 0.0]], "buttons": []}) == []


def test_pick_keys_only_reads_first_three_steps():
    pred = {
        "j_left": [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.95, 0.95]],
        "buttons": [[0.0] * 21, [0.0] * 21, [0.0] * 21, _btns(**{str(BTN_SOUTH): 1.0})],
    }
    assert pick_keys(pred) == []


# -- parse & look -------------------------------------------------------------


def test_parse_play_and_watch_nitrogen():
    s1 = parse("play 30")[0]
    assert s1.verb == "watch" and s1.numbers == (30,) and s1.nitrogen is True and s1.rest == pytest.approx(NITROGEN_REST)

    s2 = parse("play 45 rest 80")[0]
    assert s2.verb == "watch" and s2.numbers == (45,) and s2.nitrogen is True and s2.rest == pytest.approx(0.08)

    s3 = parse("watch 20 nitrogen")[0]
    assert s3.verb == "watch" and s3.numbers == (20,) and s3.nitrogen is True and s3.rest == pytest.approx(NITROGEN_REST)

    s4 = parse("watch 20 rest 100 nitrogen")[0]
    assert s4.verb == "watch" and s4.numbers == (20,) and s4.nitrogen is True and s4.rest == pytest.approx(0.1)

    for bad in ("play", "play 10 fast", "watch 10 nitrogen saved", "watch 10 nitrogen reflex"):
        with pytest.raises(DesktopError):
            parse(bad)


def test_look_advertises_nitrogen_when_configured():
    h, _, _ = make()
    assert "NitroGen" not in h.look()[1]
    h.options = Options(nitrogen_url="http://127.0.0.1:5556")
    _, where = h.look()
    assert "NitroGen game player is on: in desktop_do you can write 'play 60' to let NitroGen see and play the game directly." in where
    h._screen.sharp = lambda: Image.new("RGB", (200, 200), (10, 20, 30))
    _, closeup = h.look("100 100 500 500")
    assert "NitroGen" not in closeup


def test_play_requires_configured_nitrogen_url():
    h, screen, _ = make()
    _, said = h.do("chromium", "play 2")
    assert "No NitroGen game server is configured" in said and screen.did == []


# -- end-to-end against localhost ThreadingHTTPServer -------------------------


def test_end_to_end_play_against_localhost_server():
    resets = []
    received_images = []
    preds = iter([
        {"j_left": [[0.85, 0.0]], "j_right": [[0.0, 0.0]], "buttons": [_btns(**{str(BTN_SOUTH): 0.9})]},
        {"j_left": [[-0.9, 0.0]], "j_right": [[0.0, 0.0]], "buttons": [_btns(**{str(BTN_EAST): 0.8})]},
    ])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            if self.path == "/reset":
                resets.append(1)
                payload = json.dumps({"status": "ok"}).encode()
            elif self.path == "/predict":
                img = Image.open(io.BytesIO(body))
                img.load()
                received_images.append(img)
                pred = next(preds, {"j_left": [[0.0, 0.0]], "buttons": []})
                payload = json.dumps({"status": "ok", "pred": pred}).encode()
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        firefox = Window("Subway Surfers — Mozilla Firefox", "firefox", 42)
        h, screen, kwin = make(firefox)
        h.options = Options(nitrogen_url=f"http://127.0.0.1:{port}")
        # Full screen is 1000x1000, image is 400x400; game window is right half, vault overlaps top-right
        kwin.stack = [
            (firefox.title, firefox.app, (500, 0, 500, 1000), True),
            ("Passwords", "org.keepassxc.KeePassXC", (500, 0, 500, 500), True),
        ]

        # Build a bright green screen so we can verify private-window masking + cropping
        frame_img = Image.new("RGB", (400, 400), (40, 220, 60))
        screen.latest = lambda: frame_img
        ticks = iter([True, True, False])

        def wait_news(_seen, _timeout):
            if next(ticks, False):
                screen.count += 1
                return True
            return False

        screen.wait_news = wait_news
        _, said = h.do("firefox", "play 2 rest 0")

        assert "Error" not in said
        assert len(resets) == 1
        assert len(received_images) == 2
        for img in received_images:
            assert img.size == (256, 256) and img.mode == "RGB"
            # Top half of cropped game window was covered by KeePassXC -> masked black
            r, g, b = img.getpixel((128, 32))
            assert max(r, g, b) < 20
            # Bottom half of cropped game window was visible -> still green
            r2, g2, b2 = img.getpixel((128, 200))
            assert g2 > 180 and r2 < 80

        pressed = [d[1] for d in screen.did if d[0] == "key" and d[2] is True]
        assert pressed == [KEYS["right"], KEYS["up"], KEYS["left"], KEYS["down"]]
        assert "Rules used: 1. 2 times." in said
        assert h.film and h.film.startswith(b"\xff\xd8")
    finally:
        guard.set_private(())
        server.shutdown()
        server.server_close()


def test_client_auto_reconnects_after_server_closes_connection():
    calls = []

    class CloseOnceHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            calls.append(self.path)
            payload = json.dumps({"status": "ok", "pred": {"j_left": [[0.9, 0.0]], "buttons": []}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            # Force connection close on first response so next call hits stale socket / reconnects
            if len(calls) == 1:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), CloseOnceHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = NitroGenClient(f"http://127.0.0.1:{port}")
    try:
        client.reset()
        pred = client.predict(Image.new("RGB", (64, 64), (10, 20, 30)))
        assert pick_keys(pred) == ["Right"]
        assert calls == ["/reset", "/predict"]
    finally:
        client.close()
        server.shutdown()
        server.server_close()
