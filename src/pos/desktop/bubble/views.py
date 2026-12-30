"""The bubble's window: which program draws it, and how it gets the state.

The window is a separate program (Qt's `qml`, or the system's Python with
GTK 4). It asks this process for the state over a local address and sends
clicks back. Each request needs a random key, handed over in an owner-only
file: other programs on this computer, the agent's shell among them, can't
press Approve here.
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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TITLE = "POS"  # how the desktop connector knows this window, and never uses it
APP_ID = "pos-bubble"
KEY_HEADER = "X-Bubble-Key"
_MAX_BODY = 64 * 1024
_POLL = 20.0

_QML = ("qml6", "qml-qt6", "/usr/lib/qt6/bin/qml", "/usr/lib64/qt6/bin/qml", "/usr/lib/x86_64-linux-gnu/qt6/bin/qml", "/usr/lib/aarch64-linux-gnu/qt6/bin/qml")
_QML_MODULES = ("/usr/lib/qt6/qml", "/usr/lib64/qt6/qml", "/usr/lib/x86_64-linux-gnu/qt6/qml", "/usr/lib/aarch64-linux-gnu/qt6/qml")
INSTALL_HINT = "install Qt 6's QML runner (qt6-declarative), or GTK 4 for Python (python3-gi and gir1.2-gtk-4.0)"

# What a window needs from the environment. Everything else stays out: pos's
# own holds API keys.
_ENV = ("HOME", "PATH", "USER", "LANG", "LANGUAGE", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "DESKTOP_SESSION")
_ENV_PREFIXES = ("LC_", "XDG_", "QT_", "QML", "KDE_", "PLASMA_", "GTK_", "GDK_", "PULSE_", "PIPEWIRE_")


def window_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k in _ENV or k.startswith(_ENV_PREFIXES)}


@dataclass(frozen=True)
class View:
    """One way to draw the window: a command, and what it adds to the environment."""

    name: str
    command: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)


def _has_gtk() -> bool:
    if not os.access("/usr/bin/python3", os.X_OK):
        return False
    check = "import gi; gi.require_version('Gtk', '4.0')"
    try:
        return subprocess.run(["/usr/bin/python3", "-I", "-c", check], capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def candidates(env: Mapping[str, str], qml: str | None = None, layer_shell: bool | None = None, gtk: Callable[[], bool] = _has_gtk) -> list[View]:
    """The ways to draw the window here, best first."""
    if qml is None:
        qml = next((found for c in _QML if (found := shutil.which(c))), None)
    if layer_shell is None:
        layer_shell = any(Path(d, "org/kde/layershell/qmldir").is_file() for d in _QML_MODULES)
    wayland, x11 = bool(env.get("WAYLAND_DISPLAY")), bool(env.get("DISPLAY"))
    gnome = "gnome" in env.get("XDG_CURRENT_DESKTOP", "").lower()
    found = []
    if qml:
        run = (qml, "--transparent")
        if wayland and layer_shell and not gnome:  # GNOME has no layer shell
            found.append(View("layer", (*run, str(HERE / "BubbleLayer.qml")), {"QT_QPA_PLATFORM": "wayland"}))
        if x11:  # also under Wayland, through XWayland: there a window may ask to stay on top
            found.append(View("x11", (*run, str(HERE / "BubbleWindow.qml")), {"QT_QPA_PLATFORM": "xcb"}))
        if wayland:
            found.append(View("window", (*run, str(HERE / "BubbleWindow.qml")), {"QT_QPA_PLATFORM": "wayland"}))
    if (wayland or x11) and gtk():
        found.append(View("gtk", ("/usr/bin/python3", "-I", str(HERE / "view_gtk.py"))))
    return found


class ViewServer:
    """Gives the window the state and takes its clicks, on 127.0.0.1 only."""

    def __init__(self, state: Callable[[int, float], dict], act: Callable[[dict], None]) -> None:
        self.key = secrets.token_urlsafe(32)
        self.seen = threading.Event()  # a window has asked for the state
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

            def _reply(self, status: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 -- the base class's name
                if not self._allowed():
                    return
                outer.seen.set()
                after = self.path.rpartition("after=")[2]
                try:
                    self._reply(200, state(int(after) if after.isdigit() else 0, _POLL))
                except OSError:  # the window closed while waiting
                    self.close_connection = True

            def do_POST(self) -> None:  # noqa: N802
                if not self._allowed():
                    return
                size = self.headers.get("Content-Length") or ""
                if not size.isdigit() or int(size) > _MAX_BODY:
                    self.close_connection = True
                    self._reply(413, {})
                    return
                try:
                    body = json.loads(self.rfile.read(int(size)))
                except ValueError:
                    body = None
                if isinstance(body, dict):
                    act(body)
                self._reply(200 if isinstance(body, dict) else 400, {})

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_: Any) -> None:
                pass  # a closing window drops its connections

        self._http = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_address[1]}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


class Window:
    """The window program while it runs."""

    def __init__(self, server: ViewServer, views: list[View], wait: float = 6.0) -> None:
        self._server = server
        self._views = views
        self._wait = wait
        self._dir = Path(tempfile.mkdtemp(prefix="pos-bubble-", dir=os.environ.get("XDG_RUNTIME_DIR") or None))  # owner-only
        self.process: subprocess.Popen | None = None
        self.view: View | None = None

    def open(self) -> str | None:
        """Tries each view until one is showing. Returns why none is."""
        key = self._dir / "key.json"
        key.touch(0o600)
        key.write_text(json.dumps({"url": self._server.url, "key": self._server.key}), encoding="utf-8")
        why = INSTALL_HINT
        for view in self._views:
            self._server.seen.clear()
            env = {**window_env(os.environ), "QML_XHR_ALLOW_FILE_READ": "1", "QT_FORCE_STDERR_LOGGING": "1", **view.env}
            log = self._dir / f"{view.name}.log"
            with log.open("wb") as out:
                separator = () if view.name == "gtk" else ("--",)
                self.process = subprocess.Popen(
                    [*view.command, *separator, str(key)], env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, cwd=self._dir)
            deadline = time.monotonic() + self._wait
            while time.monotonic() < deadline and self.process.poll() is None:
                if self._server.seen.wait(0.05):
                    self.view = view
                    return None
            self._kill()
            lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            why = f"the window didn't open ({lines[-1][:200]})" if lines else "the window didn't open"
        return why

    def _kill(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def close(self) -> None:
        self._kill()
        shutil.rmtree(self._dir, ignore_errors=True)
