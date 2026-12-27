"""The desktop connector: the apps on the user's Linux desktop.

    python -m pos.servers.desktop

Two ways to use an app. By name: it is read as a short list of numbered
controls, through the accessibility service every Linux desktop has, so a
model that can't see images can use it, and the mouse doesn't move. By
sight: pictures of the screen, and steps with the mouse and keyboard, for
games and apps that name nothing. The desktop asks the user before it
shares the screen and control.

Off until switched on in Settings → Plugins. While it runs, accessibility is
on for the session; it goes back to how it was when the connector stops.
Stop in the chat reaches a call that is already running: pos touches the
file named by POS_DESKTOP_STOP, which is checked between steps.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP, Image

from pos.desktop import guard
from pos.desktop.atspi import Atspi, DesktopError, Stopped
from pos.desktop.engine import Desktop
from pos.desktop.hands import Hands, find_app

STOP_ENV = "POS_DESKTOP_STOP"
# Screen sharing ends by itself after this long without use.
IDLE_SECONDS = 600


class Session:
    """The connection to the desktop: opened on the first call, one call at a time."""

    def __init__(self, stop_file: Path | None, blocked: set[tuple[str, int]]) -> None:
        self.stop_file = stop_file
        # Left behind while pos has accessibility switched on, so a crash
        # doesn't leave it on for good: the next run knows to put it back.
        self.marker = stop_file.with_name("switched-on") if stop_file else None
        self.blocked = blocked
        self._lock = threading.Lock()
        self._bus: Atspi | None = None
        self._desktop: Desktop | None = None
        self._hands: Hands | None = None
        self._idle: threading.Timer | None = None
        self._restore = False

    def hands(self) -> Hands:
        """Called while working, so under the lock."""
        assert self._desktop is not None
        if self._hands is None:
            self._hands = Hands(self._desktop, self.stop_file.with_name("portal-token") if self.stop_file else None)
        return self._hands

    def _rest_later(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
        self._idle = threading.Timer(IDLE_SECONDS, self._rest)
        self._idle.daemon = True
        self._idle.start()

    def _rest(self) -> None:
        with self._lock:
            if self._hands is not None:
                self._hands.close()

    def _stop_time(self) -> int:
        try:
            return self.stop_file.stat().st_mtime_ns if self.stop_file else 0
        except OSError:
            return 0

    def _open(self) -> Desktop:
        if self._desktop is None:
            bus = Atspi()
            left_on = bool(self.marker and self.marker.exists())
            was_on = bus.enabled()
            self._restore = left_on or not was_on
            if self._restore and self.marker:
                self.marker.touch()
            self._bus = bus
            if not was_on:
                bus.set_enabled(True)
                time.sleep(1)  # running apps notice and start answering
            self._desktop = Desktop(bus, self.blocked)
        return self._desktop

    def run(self, work: Callable[[Desktop], Any]) -> Any:
        # Read before the lock: a Stop pressed while waiting for it counts.
        started = self._stop_time()

        def check() -> None:
            if self._stop_time() != started:
                raise Stopped

        with self._lock:
            try:
                check()
                desktop = self._open()
                desktop.bus.check = check
                return work(desktop)
            except DesktopError as e:
                return f"Error: {e}" if not isinstance(e, Stopped) else str(e)
            except (OSError, EOFError) as e:  # the desktop's bus went away
                self._drop()
                return f"Error: lost the connection to the desktop ({type(e).__name__}). Try again."
            finally:
                if self._hands is not None:
                    self._rest_later()  # counted from the end: one call may take ten minutes

    def _drop(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
        if self._hands is not None:
            self._hands.close()
            self._hands = None
        if self._bus is not None:
            self._bus.close()
        self._bus = self._desktop = None

    def close(self) -> None:
        if self._bus is None:
            return
        try:
            if self._restore:
                self._bus.set_enabled(False)
                if self.marker:
                    self.marker.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001 -- shutting down
            print(f"pos desktop: accessibility stayed on ({e})", file=sys.stderr)
        self._drop()


def _blocked_origins() -> set[tuple[str, int]]:
    out = set()
    for origin in filter(None, os.environ.get("POS_BLOCKED_ORIGINS", "").split(";")):
        o = urlsplit(origin)
        out.add(((o.hostname or "").lower(), o.port or (443 if o.scheme == "https" else 80)))
    return out


def desktop_server(session: Session) -> FastMCP:
    server = FastMCP("desktop")

    async def run(work: Callable[[Desktop], Any]) -> Any:
        # In a thread: pos pings the server while a slow app is being read.
        return await asyncio.to_thread(session.run, work)

    @server.tool()
    async def desktop_windows() -> str:
        """List the apps open on the user's desktop, with their window titles."""
        return await run(lambda d: d.windows())

    @server.tool()
    async def desktop_snapshot(app: str, find: str = "") -> str:
        """Read an open app: its text, and each control tagged by a ref to click or type into.
        app: a name from desktop_windows. find: only what contains these words, for a big window."""
        return await run(lambda d: d.snapshot(app, find))

    @server.tool()
    async def desktop_click(app: str, element: str, ref: str) -> str:
        """Press a control in an app. element: its name exactly as the snapshot shows it; ref: its ref.
        Returns what changed."""
        return await run(lambda d: d.click(app, element, ref))

    @server.tool()
    async def desktop_type(app: str, element: str, ref: str, text: str, replace_all: bool = False) -> str:
        """Put text into a field in an app. element: its name exactly as the snapshot shows it; ref: its ref.
        A one-line field is replaced; a document gets the text at its end, unless replace_all is true."""
        return await run(lambda d: d.type(app, element, ref, text, replace_all))

    @server.tool()
    async def desktop_open(app: str, url: str = "") -> str:
        """Open an installed app by name. url: a web page to open in it instead, when app is a browser."""
        def work(d: Desktop) -> str:
            command, name = _opening(app, url, session.blocked)
            _launch(command)
            time.sleep(1.5)
            return f"Opening {name}. Look before going on: it may need a moment."
        return await run(work)

    @server.tool()
    async def desktop_screen() -> Any:
        """A picture of the user's screen, and which window is in front."""
        return await run(lambda _d: _seen(session.hands().look()))

    @server.tool()
    async def desktop_do(app: str, steps: str) -> Any:
        """Use the mouse and keyboard in an app by sight, then see the screen again. app: the app the steps
        are for. steps: one per line, run in order without pause. X and Y are places on the picture from
        0 to 1000: 0 0 is its top left, 1000 1000 its bottom right.
        click X Y | double X Y | right X Y | move X Y | drag X1 Y1 X2 Y2 | press KEY [times] (Enter, Left, ctrl+c) |
        hold KEY MS | type TEXT | scroll up|down|left|right [notches] | wait MS
        For a game too fast to answer yourself: watch SECONDS (up to 600; it ends sooner when nothing moves any more),
        then rules on the next lines, which are checked against the screen many times a second: if 500 640 is red and 300 640 is not orange: press Up; press Left
        (or: stop). Rules don't remember, so test where the player is now as well as where the danger is. Colours: red orange yellow green cyan blue purple pink white grey black brown."""
        def work(_d: Desktop) -> Any:
            hands = session.hands()
            seen = _seen(hands.do(app, steps))
            if hands.film:
                seen += ["The last moments of the watch, each the whole screen, 0.25 seconds apart, oldest first, left to "
                         "right then down. Work out from them where things were when the rules should have acted:",
                         Image(data=hands.film, format="jpeg")]
            return seen
        return await run(work)

    return server


def _seen(result: tuple[bytes, str]) -> list[Any]:
    picture, words = result
    return [words, Image(data=picture, format="jpeg")]


def _opening(app: str, url: str, blocked: set[tuple[str, int]]) -> tuple[list[str], str]:
    """The command that opens an app, and what it opens."""
    if guard.is_blocked(app):
        raise DesktopError(f"{app} is off limits.")
    entry, name = find_app(app)
    if guard.is_blocked(entry, name):
        raise DesktopError(f"{name} is off limits.")
    if guard.is_terminal(entry) and not guard.is_terminal(app):
        raise DesktopError(f'{name} is a terminal. Pass app="{entry}", so the user is asked.')
    if not url:
        return ["gtk-launch", entry], name
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DesktopError("Only http and https addresses can be opened.")
    if (parts.hostname.rstrip(".").lower(), parts.port or (443 if parts.scheme == "https" else 80)) in blocked:
        raise DesktopError("pos's own address can't be opened.")
    return ["gtk-launch", entry, url], f"{url} in {name}"


def _launch(command: list[str]) -> None:
    # Through the user's service manager where there is one: it has the whole
    # desktop environment, while a connector gets only a few variables.
    if shutil.which("systemd-run"):
        command = ["systemd-run", "--user", "--collect", "--quiet", "--", *command]
    try:
        subprocess.run(command, timeout=10, check=True, capture_output=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise DesktopError(f"It didn't open ({type(e).__name__}).") from None


def main() -> None:
    path = os.environ.get(STOP_ENV, "").strip()
    session = Session(Path(path) if path else None, _blocked_origins())
    try:
        desktop_server(session).run("stdio")
    finally:
        session.close()


if __name__ == "__main__":
    main()
