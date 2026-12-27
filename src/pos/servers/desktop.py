"""The desktop connector: the apps on the user's Linux desktop.

    python -m pos.servers.desktop

Reads an app as a short list of numbered controls and uses them by number,
through the accessibility service every Linux desktop has. No screenshots,
so a model that can't see images can use it, and the mouse doesn't move.

Off until switched on in Settings → Plugins. While it runs, accessibility is
on for the session; it goes back to how it was when the connector stops.
Stop in the chat reaches a call that is already running: pos touches the
file named by POS_DESKTOP_STOP, which is checked between steps.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP

from pos.desktop.atspi import Atspi, DesktopError, Stopped
from pos.desktop.engine import Desktop

STOP_ENV = "POS_DESKTOP_STOP"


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
        self._restore = False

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

    def run(self, work: Callable[[Desktop], str]) -> str:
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

    def _drop(self) -> None:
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

    async def run(work: Callable[[Desktop], str]) -> str:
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

    return server


def main() -> None:
    path = os.environ.get(STOP_ENV, "").strip()
    session = Session(Path(path) if path else None, _blocked_origins())
    try:
        desktop_server(session).run("stdio")
    finally:
        session.close()


if __name__ == "__main__":
    main()
