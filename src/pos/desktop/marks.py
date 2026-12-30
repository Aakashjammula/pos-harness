"""Showing the user where: circles, boxes, arrows, notes and AI pointer ripples.

For "where do I click?": pos points and the user does it. The drawing is a
persistent click-through overlay window fed over a localhost-only HTTP endpoint
with a random per-session key, so updates happen in <10 ms without respawning
Qt on every call.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pos.desktop.atspi import DesktopError
from pos.desktop.bubble import views

HERE = Path(__file__).resolve().parent
MAX_MARKS = 12
MAX_NOTE = 160
SECONDS = (1, 60)
KEY_HEADER = "X-Marks-Key"
_POLL = 20.0
_START_WAIT = 2.0
# How many places each mark needs.
_KINDS = {"circle": 1, "arrow": 1, "note": 1, "box": 2, "pointer": 1, "ripple": 1}


def parse(marks: str) -> list[dict[str, Any]]:
    """The marks of a call, one per line: `circle 500 320 the Save button`."""
    out = []
    for line in marks.replace("\\n", "\n").splitlines():
        if not line.strip():
            continue
        kind, *words = line.replace(",", " ", 3).split()
        kind = kind.lower()
        count = _KINDS.get(kind, 0) * 2
        try:
            if not count:
                raise ValueError
            places = [int(float(w)) for w in words[:count]]
            if len(places) < count or not all(0 <= p <= 1000 for p in places):
                raise ValueError
        except ValueError:
            raise DesktopError(f"Can't read the mark {line.strip()[:80]!r}. Use: circle X Y [words], arrow X Y [words], "
                               "box X1 Y1 X2 Y2 [words] or note X Y words, with places from 0 to 1000.") from None
        text = " ".join(words[count:])[:MAX_NOTE]
        if kind == "note" and not text:
            raise DesktopError("A note needs words.")
        out.append({"kind": kind, "at": places, "text": text})
    if not out:
        raise DesktopError("No marks given.")
    if len(out) > MAX_MARKS:
        raise DesktopError(f"Too many marks: at most {MAX_MARKS} at once.")
    return out


class _MarksServer:
    """Serves the current overlay marks over 127.0.0.1 with long-polling."""

    def __init__(self, state: Any) -> None:
        self.key = secrets.token_urlsafe(32)
        self.seen = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None:
                pass

            def _allowed(self) -> bool:
                if hmac.compare_digest((self.headers.get(KEY_HEADER) or "").encode(), outer.key.encode()):
                    return True
                self.close_connection = True
                self._reply(403, {})
                return False

            def _reply(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if not self._allowed():
                    return
                outer.seen.set()
                after = self.path.rpartition("after=")[2]
                try:
                    self._reply(200, state(int(after) if after.isdigit() else 0, _POLL))
                except OSError:
                    self.close_connection = True

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_: Any) -> None:
                pass

        self._http = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_address[1]}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


class Marks:
    """Persistent click-through overlay. New marks replace the old ones in <10 ms."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._version = 0
        self._marks: list[dict[str, Any]] = []
        self._seconds: float = 0.0
        self._closed = False
        self._server: _MarksServer | None = None
        self._process: subprocess.Popen | None = None
        self._dir: Path | None = None
        self._unavailable = False
        self._starting = False

    def _state(self, after: int, timeout: float) -> dict[str, Any]:
        with self._cond:
            if not self._closed and self._version <= after:
                self._cond.wait(timeout)
            return {
                "v": self._version,
                "marks": list(self._marks),
                "seconds": self._seconds,
                "closed": self._closed,
            }

    def _ensure(self) -> None:
        if self._process is not None and self._process.poll() is None and self._server is not None:
            return
        self._stop_process()
        command, env = _drawer(os.environ)
        if self._server is None:
            self._server = _MarksServer(self._state)
        self._server.seen.clear()
        if self._dir is None:
            self._dir = Path(tempfile.mkdtemp(prefix="pos-marks-", dir=os.environ.get("XDG_RUNTIME_DIR") or None))
        key_file = self._dir / "key.json"
        key_file.touch(0o600)
        key_file.write_text(json.dumps({"url": self._server.url, "key": self._server.key}), encoding="utf-8")
        try:
            self._process = subprocess.Popen(
                [*command, "--", str(key_file)],
                env={**views.window_env(os.environ), **env, "QML_XHR_ALLOW_FILE_READ": "1"},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            self._stop_process()
            raise DesktopError(f"Can't draw on the screen ({type(e).__name__}).") from None
        deadline = time.monotonic() + _START_WAIT
        while time.monotonic() < deadline and self._process.poll() is None:
            if self._server.seen.wait(0.05):
                return
        self._stop_process()
        raise DesktopError("The drawing couldn't be shown on this desktop. Describe the place in words instead.")

    def _stop_process(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(1.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def show(self, marks: str, seconds: int) -> str:
        return self.draw(parse(marks), seconds)

    def draw(self, found: list[dict[str, Any]], seconds: int) -> str:
        seconds = min(SECONDS[1], max(SECONDS[0], seconds))
        with self._cond:
            self._closed = False
            self._marks = list(found)
            self._seconds = float(seconds)
            self._version += 1
            self._cond.notify_all()
        self._ensure()
        return f"Showing {len(found)} mark{'s' * (len(found) != 1)} for {seconds} seconds. The user can click through them."

    def pulse(self, x: int | float, y: int | float, label: str = "", seconds: float = 0.9) -> None:
        """Flash the AI pointer and click ripple at (x, y) on the 0-1000 grid. Non-blocking, best-effort."""
        if self._unavailable:
            return
        px = max(0, min(1000, round(x)))
        py = max(0, min(1000, round(y)))
        found = [
            {"kind": "ripple", "at": [px, py], "text": ""},
            {"kind": "pointer", "at": [px, py], "text": label[:MAX_NOTE]},
        ]
        with self._cond:
            self._closed = False
            self._marks = found
            self._seconds = max(0.2, min(5.0, float(seconds)))
            self._version += 1
            self._cond.notify_all()
        if self._process is not None and self._process.poll() is None and self._server is not None:
            return
        if self._starting:
            return
        self._starting = True

        def _bg() -> None:
            try:
                self._ensure()
            except Exception:  # noqa: BLE001 -- best-effort visual feedback
                self._unavailable = True
            finally:
                self._starting = False

        threading.Thread(target=_bg, daemon=True).start()

    def clear(self) -> None:
        """Hide any marks currently shown while keeping the overlay warm."""
        with self._cond:
            if not self._marks and self._seconds == 0.0:
                return
            self._marks = []
            self._seconds = 0.0
            self._version += 1
            self._cond.notify_all()

    def close(self) -> None:
        """Shut down the persistent overlay and its local server cleanly."""
        with self._cond:
            self._closed = True
            self._marks = []
            self._seconds = 0.0
            self._version += 1
            self._cond.notify_all()
        self._stop_process()
        server, self._server = self._server, None
        if server is not None:
            server.close()
        directory, self._dir = self._dir, None
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)


def _drawer(env: Any) -> tuple[list[str], dict[str, str]]:
    """The program that draws here, and what it adds to the environment."""
    qml = next((found for c in views._QML if (found := shutil.which(c))), None)
    if not qml:
        raise DesktopError("Drawing on the screen needs Qt 6's QML runner (qt6-declarative).")
    layers = any(Path(d, "org/kde/layershell/qmldir").is_file() for d in views._QML_MODULES)
    if env.get("WAYLAND_DISPLAY") and layers and "gnome" not in env.get("XDG_CURRENT_DESKTOP", "").lower():
        return [qml, "--transparent", str(HERE / "MarksLayer.qml")], {"QT_QPA_PLATFORM": "wayland"}
    if env.get("DISPLAY"):  # under Wayland too: only there may a window ask to stay on top
        return [qml, "--transparent", str(HERE / "MarksWindow.qml")], {"QT_QPA_PLATFORM": "xcb"}
    raise DesktopError("This desktop has no way to draw over other windows. Describe the place in words instead.")
