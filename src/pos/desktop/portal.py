"""Seeing the screen and using the mouse and keyboard through the desktop portal.

The way KDE and GNOME offer it on Wayland: the user allows it once in the
desktop's own dialog, and an indicator shows while it is on. One portal
session carries both the picture and the input.

Pictures come from GStreamer's command line program rather than its Python
bindings, which have no wheel and so are missing from pos's environment.
"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pos.desktop.atspi import DesktopError

_BUS, _PATH = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
_REMOTE, _CAST = "org.freedesktop.portal.RemoteDesktop", "org.freedesktop.portal.ScreenCast"
KEYBOARD, POINTER, MONITOR = 1, 2, 1
ASK_SECONDS = 90
MAX_EDGE = 1280
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
# One wheel notch, as the smooth-scroll call counts it.
NOTCH = 15.0


class Screen:
    """The newest picture of a shared screen, read from GStreamer in the background."""

    def __init__(self, fd: int, node: int, size: tuple[int, int]) -> None:
        scale = min(1.0, MAX_EDGE / max(size))
        self.width, self.height = (max(2, int(n * scale) // 2 * 2) for n in size)
        self._frame: bytes | None = None
        self.count = 0  # pictures so far; the desktop sends one only when something changed
        self._news = threading.Condition()
        caps = f"video/x-raw,format=RGB,width={self.width},height={self.height},pixel-aspect-ratio=1/1"
        self._process = subprocess.Popen(
            ["gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}", f"path={node}", "always-copy=true", "!",
             "queue", "max-size-buffers=1", "leaky=downstream", "!", "videoconvert", "!", "videoscale", "!", caps, "!",
             "fdsink", "fd=1", "sync=false"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(fd,),
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        # GStreamer pads each row of an RGB picture to four bytes.
        self.stride = (self.width * 3 + 3) // 4 * 4
        size, stdout = self.stride * self.height, self._process.stdout
        assert stdout is not None
        while frame := stdout.read(size):
            if len(frame) < size:
                break
            with self._news:
                self._frame = frame
                self.count += 1
                self._news.notify_all()
        with self._news:
            self._news.notify_all()

    @property
    def alive(self) -> bool:
        return self._process.poll() is None

    def latest(self, timeout: float = 5.0) -> Any:
        """The newest picture, as a PIL image."""
        from PIL import Image

        with self._news:
            self._news.wait_for(lambda: self._frame is not None or not self.alive, timeout)
            frame = self._frame
        if frame is None:
            raise DesktopError("The desktop shared no picture of the screen.")
        return Image.frombytes("RGB", (self.width, self.height), frame, "raw", "RGB", self.stride)

    def wait_news(self, seen: int, timeout: float) -> bool:
        with self._news:
            return self._news.wait_for(lambda: self.count > seen or not self.alive, timeout) and self.count > seen

    def close(self) -> None:
        self._process.kill()
        self._process.wait()


class Portal:
    """Mouse, keyboard and screen on a desktop with the RemoteDesktop portal."""

    def __init__(self, token_file: Path | None, check: Callable[[], None]) -> None:
        if not shutil.which("gst-launch-1.0"):
            raise DesktopError("Seeing the screen needs GStreamer with its PipeWire plugin "
                               "(packages gstreamer and gst-plugin-pipewire).")
        from jeepney.io.blocking import open_dbus_connection

        self.check = check
        self._token_file = token_file
        self._conn = open_dbus_connection("SESSION", enable_fds=True)
        self._signals: deque[Any] = deque(maxlen=200)
        self._session = ""
        self.screen: Screen | None = None
        try:
            self._start()
        except BaseException:
            self.close()
            raise

    # -- D-Bus ------------------------------------------------------------------

    def _call(self, interface: str, method: str, signature: str | None = None, body: tuple = (),
              path: str = _PATH, timeout: float = 10) -> tuple:
        from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call

        serial = next(self._conn.outgoing_serial)
        self._conn.send_message(new_method_call(DBusAddress(path, _BUS, interface), method, signature, body), serial=serial)
        deadline = time.monotonic() + timeout
        while True:
            message = self._conn.receive(timeout=max(0.01, deadline - time.monotonic()))
            if message.header.message_type is MessageType.signal:
                self._signals.append(message)
            elif message.header.fields.get(HeaderFields.reply_serial) == serial:
                if message.header.message_type is MessageType.error:
                    raise DesktopError(f"The desktop refused {method}: {message.body[0] if message.body else ''}")
                return message.body

    def _request(self, interface: str, method: str, signature: str, args: tuple, options: dict, timeout: float) -> dict:
        """A portal call whose answer comes later, as a signal."""
        from jeepney import HeaderFields, MessageType

        token = f"pos{random.randrange(1 << 30)}"
        path = f"{_PATH}/request/{self._conn.unique_name[1:].replace('.', '_')}/{token}"
        self._call(interface, method, signature, (*args, {**options, "handle_token": ("s", token)}))
        deadline = time.monotonic() + timeout
        while True:
            self.check()
            while self._signals:
                message = self._signals.popleft()
                if message.header.fields.get(HeaderFields.path) == path:
                    code, results = message.body
                    if code:
                        raise DesktopError("The user didn't allow screen sharing and remote control.")
                    return {k: v[1] for k, v in results.items()}
            if time.monotonic() > deadline:
                self._call("org.freedesktop.portal.Request", "Close", path=path)
                raise DesktopError("Nobody answered the desktop's permission dialog. Ask the user to allow it, then try again.")
            try:
                message = self._conn.receive(timeout=0.1)
            except TimeoutError:
                continue
            if message.header.message_type is MessageType.signal:
                self._signals.append(message)

    def _start(self) -> None:
        session = self._request(_REMOTE, "CreateSession", "a{sv}", (),
                                {"session_handle_token": ("s", f"pos{os.getpid()}_{random.randrange(1 << 20)}")}, 10)
        self._session = session["session_handle"]
        options: dict[str, Any] = {"types": ("u", KEYBOARD | POINTER), "persist_mode": ("u", 2)}
        if token := self._load_token():
            options["restore_token"] = ("s", token)
        self._request(_REMOTE, "SelectDevices", "oa{sv}", (self._session,), options, 10)
        self._request(_CAST, "SelectSources", "oa{sv}", (self._session,),
                      {"types": ("u", MONITOR), "multiple": ("b", False), "cursor_mode": ("u", 1)}, 10)
        started = self._request(_REMOTE, "Start", "osa{sv}", (self._session, ""), {}, ASK_SECONDS)
        # Works once: each start hands out the next one.
        self._save_token(started.get("restore_token", ""))
        if started.get("devices", 0) & 3 != 3 or not started.get("streams"):
            self._save_token("")
            raise DesktopError("The user must allow both a screen and remote control. Ask them, then try again.")
        self._node, properties = started["streams"][0]
        self.size = tuple(properties["size"][1])
        self.origin = tuple(properties["position"][1]) if "position" in properties else (0, 0)
        remote = self._call(_CAST, "OpenPipeWireRemote", "oa{sv}", (self._session, {}))[0].to_raw_fd()
        try:
            self.screen = Screen(remote, self._node, self.size)
        finally:
            os.close(remote)

    def _load_token(self) -> str:
        try:
            return self._token_file.read_text(encoding="utf-8").strip() if self._token_file else ""
        except OSError:
            return ""

    def _save_token(self, token: str) -> None:
        if self._token_file is None:
            return
        if not token:
            self._token_file.unlink(missing_ok=True)
            return
        fd = os.open(self._token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)

    @property
    def alive(self) -> bool:
        """False once the user ended the sharing from the desktop's indicator."""
        return self.screen is not None and self.screen.alive

    def sharp(self) -> Any | None:
        """One picture at the screen's full size, for close-ups; None when it can't be had.

        The running stream is shrunk, which is all a whole picture needs."""
        from PIL import Image

        width, height = (int(n) // 2 * 2 for n in self.size)
        if self.screen is None or width <= self.screen.width:
            return None
        remote = self._call(_CAST, "OpenPipeWireRemote", "oa{sv}", (self._session, {}))[0].to_raw_fd()
        caps = f"video/x-raw,format=RGB,width={width},height={height},pixel-aspect-ratio=1/1"
        try:
            frame = subprocess.run(
                ["gst-launch-1.0", "-q", "pipewiresrc", f"fd={remote}", f"path={self._node}", "num-buffers=1", "always-copy=true",
                 "!", "videoconvert", "!", "videoscale", "!", caps, "!", "fdsink", "fd=1", "sync=false"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(remote,), timeout=2, check=False).stdout
        except subprocess.TimeoutExpired:
            return None
        finally:
            os.close(remote)
        stride = (width * 3 + 3) // 4 * 4
        return Image.frombytes("RGB", (width, height), frame, "raw", "RGB", stride) if len(frame) == stride * height else None

    # -- input ------------------------------------------------------------------

    def _notify(self, method: str, signature: str, *args: Any) -> None:
        self._call(_REMOTE, method, "oa{sv}" + signature, (self._session, {}, *args))

    def move(self, x: float, y: float) -> None:
        """To a place given as a share of the screen, 0 to 1."""
        self._notify("NotifyPointerMotionAbsolute", "udd", self._node, x * (self.size[0] - 1), y * (self.size[1] - 1))

    def button(self, name: str, down: bool) -> None:
        self._notify("NotifyPointerButton", "iu", BUTTONS[name], int(down))

    def scroll(self, right: int, down: int) -> None:
        # The discrete call moves KDE by a single pixel; this one works on both.
        self._notify("NotifyPointerAxis", "dd", -right * NOTCH, -down * NOTCH)

    def key(self, keysym: int, down: bool) -> None:
        self._notify("NotifyKeyboardKeysym", "iu", keysym, int(down))

    def close(self) -> None:
        if self.screen is not None:
            self.screen.close()
            self.screen = None
        try:
            if self._session:
                self._call("org.freedesktop.portal.Session", "Close", path=self._session, timeout=1)
        except (DesktopError, OSError, TimeoutError):
            pass
        self._conn.close()
