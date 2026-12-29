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
from pos.desktop.engine import Desktop, clean, is_pos_title
from pos.desktop.hands import FILM_GAP, GAME_HELP, Hands, find_app
from pos.desktop.kwin import KWin
from pos.desktop import quick
from pos.desktop.kept import Notes
from pos.desktop.lock import Locked, ScreenLock
from pos.desktop.marks import Marks
from pos.desktop.options import Options, Reader

STOP_ENV, OPTIONS_ENV = "POS_DESKTOP_STOP", "POS_DESKTOP_OPTIONS"
_GUIDE_ONLY = DesktopError("The user switched on guide only: look, and show them where to click with desktop_point. They do it themselves.")
# Screen sharing ends by itself after this long without use.
IDLE_SECONDS = 600
MAX_NUMBERS, NUMBERS_SECONDS = 60, 30


class Session:
    """The connection to the desktop: opened on the first call, one call at a time."""

    def __init__(self, stop_file: Path | None, blocked: set[tuple[str, int]], locked: Callable[[], bool] | None = None,
                 options: Callable[[], Options] = Options) -> None:
        self.options = options
        self.stop_file = stop_file
        self.locked = locked or ScreenLock()
        # Left behind while pos has accessibility switched on, so a crash
        # doesn't leave it on for good: the next run knows to put it back.
        self.marker = stop_file.with_name("switched-on") if stop_file else None
        self.blocked = blocked
        self._lock = threading.Lock()
        self._bus: Atspi | None = None
        self._desktop: Desktop | None = None
        self._hands: Hands | None = None
        self.marks = Marks()
        self.notes = Notes(stop_file.with_name("notes.json") if stop_file else None)
        self.numbers: dict[int, tuple[str, str, str]] = {}  # shown on the screen: app, name and ref of each
        self.numbers_until = 0.0
        self._idle: threading.Timer | None = None
        self._restore = False

    def hands(self) -> Hands:
        """Called while working, so under the lock."""
        assert self._desktop is not None
        if self._hands is None:
            self._hands = Hands(self._desktop, self.stop_file.with_name("portal-token") if self.stop_file else None, marks=self.marks)
            self._hands.options = self._desktop.options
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

    def prepare(self) -> None:
        """Connects, on a locked screen too: it touches no app."""
        self.run(None)

    def run(self, work: Callable[[Desktop], Any] | None) -> Any:
        # Read before the lock: a Stop pressed while waiting for it counts.
        started = self._stop_time()

        def stopped() -> None:
            if self._stop_time() != started:
                raise Stopped

        def check() -> None:
            stopped()
            if self.locked():
                raise Locked

        with self._lock:
            try:
                stopped()
                desktop = self._open()
                desktop.bus.check = check
                desktop.options = chosen = self.options()
                desktop.typist = lambda *args: self.hands().type_into(*args)
                guard.set_private(chosen.private_apps)
                if self._hands is not None:
                    self._hands.options = chosen
                if work is None:
                    return None
                check()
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
        self.marks.close()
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

    async def act(work: Callable[[Desktop], Any]) -> Any:
        """For what changes something: not when pos may only guide."""
        def allowed(d: Desktop) -> Any:
            if session.options().guide_only:
                raise _GUIDE_ONLY
            return work(d)
        return await run(allowed)

    @server.tool()
    async def desktop_windows() -> str:
        """List the open apps and their window titles."""
        return await run(lambda d: _all_windows(session, d))

    @server.tool()
    async def desktop_snapshot(app: str, find: str = "") -> str:
        """Read an open app: its text, and each control tagged by a ref to click or type into.
        app: a name from desktop_windows. find: only what contains these words, for a big window."""
        def work(d: Desktop) -> str:
            listing = d.snapshot(app, find)
            notes = session.notes.about(app)
            return f"{notes}\n{listing}" if notes else listing
        return await run(work)

    @server.tool()
    async def desktop_click(app: str, element: str, ref: str) -> str:
        """Press a control in an app. element: its name exactly as the snapshot shows it; ref: its ref.
        Returns what changed."""
        return await act(lambda d: d.click(app, element, ref))

    @server.tool()
    async def desktop_type(app: str, element: str, ref: str, text: str, replace_all: bool = False) -> str:
        """Put text into a field in an app. element: its name exactly as the snapshot shows it; ref: its ref.
        A one-line field is replaced; a document gets the text at its end, unless replace_all is true."""
        return await act(lambda d: d.type(app, element, ref, text, replace_all))

    @server.tool()
    async def desktop_open(app: str, url: str = "") -> str:
        """Open an installed app by name. url: a web page to open in it instead, when app is a browser."""
        def work(d: Desktop) -> str:
            command, name = _opening(app, url, session.blocked, session.options().only_app)
            before_windows = d.windows()
            _launch(command)
            deadline = time.monotonic() + 1.5
            while (remaining := deadline - time.monotonic()) > 0:
                time.sleep(min(0.15, remaining))
                d.bus.check()
                if d.windows() != before_windows:
                    break
            return f"Opening {name}. Look before going on: it may need a moment."
        return await act(work)

    @server.tool()
    async def desktop_screen(area: str = "") -> Any:
        """See the screen, and which window is in front. area: "X1 Y1 X2 Y2" (0 to 1000) for a sharp close-up."""
        def work(_d: Desktop) -> Any:
            hands = session.hands()
            picture, words = hands.look(area)
            front = hands.front
            notes = session.notes.about(front.app, front.title) if front and not area else ""
            return _seen((picture, f"{words}\n{notes}" if notes else words))
        return await run(work)

    @server.tool()
    async def desktop_point(marks: str, seconds: int = 12) -> str:
        """Show the user where something is by drawing on their screen. marks, one per line, places 0 to 1000:
        circle X Y [words] | arrow X Y [words] | box X1 Y1 X2 Y2 [words] | note X Y words"""
        return await run(lambda _d: session.marks.show(marks, seconds))

    @server.tool()
    async def desktop_do(app: str, steps: str) -> Any:
        """Use the mouse and keyboard in an app by sight, then see the screen. app: the app the steps are for.
        steps: one per line, run without pause. X Y: a place on the picture, 0 0 top left, 1000 1000 bottom right.
        click X Y | double X Y | right X Y | move X Y | drag X1 Y1 X2 Y2 | press KEY [times] (Enter, Left, ctrl+c) |
        hold KEY MS | type TEXT | scroll up|down|left|right [notches] [X Y] | wait MS | aim INSTRUCTION
        For a game too fast to answer yourself, send the steps "help" once: it tells how to give rules that play it."""
        if steps.strip().lower() == "help":
            return GAME_HELP

        def work(_d: Desktop) -> Any:
            session.marks.clear()  # they would cover what the steps are for
            hands = session.hands()
            seen = _seen(hands.do(app, steps))
            if hands.film:
                seen += [f"The last moments of the watch, each the whole screen, {FILM_GAP:g} seconds apart, oldest first, left to "
                         "right then down. Work out from them where things were when the rules should have acted:",
                         Image(data=hands.film, format="jpeg")]
            return seen
        return await act(work)

    @server.tool()
    async def desktop_step(app: str, step: str) -> str:
        """Internal: execute a single step mid-stream. pos doesn't offer it to models."""
        def work(_d: Desktop) -> str:
            session.marks.clear()
            return session.hands().step(app, step)
        return await act(work)

    @server.tool()
    async def desktop_quick(action: str, count: int = 0, app: str = "") -> str:
        """For pos's bubble only: a command from quick.py. pos doesn't offer it to models."""
        def work(d: Desktop) -> str:
            numbers, session.numbers = session.numbers, {}  # good for one use
            session.marks.clear()
            if action == "hide numbers":
                return "Hidden."
            if action == "show numbers":
                return _show_numbers(session)
            if session.options().guide_only:
                raise DesktopError("Guide only is on in Settings → Plugins → desktop, so pos doesn't do this.")
            if action == "number":
                if count not in numbers or time.monotonic() > session.numbers_until:
                    raise DesktopError('That number isn\'t on the screen. Say "show numbers" first.')
                owner, name, ref = numbers[count]
                if guard.is_risky(f"{guard.PREFIX}desktop_click", {"app": owner, "element": name}):
                    raise DesktopError(f'{count} is "{name}". pos doesn\'t press that by number: click it yourself.')
                d.click(owner, name, ref)
                return f'Pressed "{name}".'
            if action == "open":
                command, name = _opening(app, "", session.blocked, session.options().only_app)
                _launch(command)
                return f"Opening {name}."
            if action not in quick.STEPS:
                raise DesktopError("Unknown quick command.")
            return session.hands().quick(quick.steps(action, count), action in quick.ANYWHERE)
        return await run(work)

    return server


def _all_windows(session: Session, desktop: Desktop) -> str:
    """AT-SPI readable windows plus visible non-AT-SPI windows (games, GLFW/SDL/Java apps) from KWin."""
    base = desktop.windows()
    kwin = getattr(session._hands, "_kwin", None)
    owned = False
    if kwin is None and "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
        try:
            kwin = KWin()
            owned = True
        except (DesktopError, OSError, TimeoutError, KeyError):
            kwin = None
    if kwin is None:
        return base
    try:
        front, _ = kwin.look([])
        stack = list(getattr(kwin, "stack", []))
    except (DesktopError, OSError, TimeoutError):
        return base
    finally:
        if owned:
            kwin.close()
    only = desktop.options.only_app.lower()
    seen_titles = {line.lower() for line in base.splitlines()}
    extra: list[str] = []
    for title, app, _rect, solid in reversed(stack):
        if not solid or not (title or app):
            continue
        if is_pos_title(title) or app == "pos-bubble" or guard.is_blocked(app, title):
            continue
        if only and only not in app.lower() and only not in title.lower():
            continue
        ct = clean(title, 100)
        ca = clean(app) or "app"
        if any(ct and f'"{ct.lower()}"' in s for s in seen_titles):
            continue
        active = " (active)" if front and front.title == title and front.app == app else ""
        extra.append(f'{ca}: "{ct}"{active} (by sight)')
    if not extra:
        return base
    if base.startswith("No open windows"):
        return "Open windows, as app: title\n" + "\n".join(extra)
    return base + "\n" + "\n".join(extra)


def _show_numbers(session: Session) -> str:
    found = session.hands().numbers()[:MAX_NUMBERS]
    if not found:
        raise DesktopError("This window doesn't say where its buttons are. If it was open before pos, close it and open it again.")
    session.marks.draw([{"kind": "number", "at": list(at), "text": str(i)} for i, (*_, at) in enumerate(found, 1)], NUMBERS_SECONDS)
    session.numbers = {i: (app, name, ref) for i, (app, name, ref, _at) in enumerate(found, 1)}
    session.numbers_until = time.monotonic() + NUMBERS_SECONDS
    return 'Say "click" and a number.'


def _seen(result: tuple[bytes | None, str]) -> list[Any]:
    picture, words = result
    return [words, Image(data=picture, format="jpeg")] if picture else [words]


def _opening(app: str, url: str, blocked: set[tuple[str, int]], only: str = "") -> tuple[list[str], str]:
    """The command that opens an app, and what it opens."""
    if guard.is_blocked(app):
        raise DesktopError(f"{app} is off limits.")
    entry, name = find_app(app)
    if guard.is_blocked(entry, name):
        raise DesktopError(f"{name} is off limits.")
    if only and only.lower() not in f"{entry} {name}".lower():
        raise DesktopError(f"The user shares only {only} with pos.")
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
        # Only the starter ends with its unit: otherwise the app it started is killed with it.
        command = ["systemd-run", "--user", "--collect", "--quiet", "--property=KillMode=process", "--", *command]
    try:
        subprocess.run(command, timeout=10, check=True, capture_output=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise DesktopError(f"It didn't open ({type(e).__name__}).") from None


def main() -> None:
    path = os.environ.get(STOP_ENV, "").strip()
    chosen = os.environ.get(OPTIONS_ENV, "").strip()
    session = Session(Path(path) if path else None, _blocked_origins(), options=Reader(Path(chosen) if chosen else None))
    # Now, not at the first call: a browser looks only once, when it opens, whether anything wants to read it.
    threading.Thread(target=session.prepare, daemon=True).start()
    try:
        desktop_server(session).run("stdio")
    finally:
        session.close()


if __name__ == "__main__":
    main()
