"""Doing things by sight: steps on a picture of the screen, and a new picture.

For what the accessibility list can't reach -- games, canvases, videos,
apps that name nothing. One call carries several steps, one per line, so a
game doesn't wait for the model between key presses:

    click 500 320
    press right 3
    type hello

Places are on a grid of 0 to 1000 over the whole picture, both ways.

A game too fast for a model to answer gets rules instead: `watch 20`, then
lines like `if 500 700 is red and 500 600 is not red: press Up`. pos checks
them against every new picture itself, many times a second.

Before each step pos looks at which window would receive it. Steps only go
to the app the call named (that name is what the user approved), never to
pos itself or a password manager, and they stop when the user takes the
mouse. A click on something named "Pay" or "Delete" is refused here, so it
goes through desktop_click, where it asks.
"""

from __future__ import annotations

import colorsys
import io
import json
import os
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pos.desktop import guard
from pos.desktop.atspi import DesktopError
from pos.desktop.engine import Desktop, clean, is_pos_title, label
from pos.desktop.kwin import KWin, Window

MAX_STEPS = 60
MAX_SECONDS = 20.0
JPEG_QUALITY = 70
STILL = 0.12  # no news from the screen for this long: it has settled
SETTLE = 0.7  # ... or this long passed: a game never settles
KEY_DOWN = 0.03  # long enough for a game that looks at the keys once per frame
KEY_GAP = 0.012
MOVED = 12  # pixels: less is a bumped table

KEYS = {
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "escape": 0xFF1B, "space": 0x20,
    "backspace": 0xFF08, "delete": 0xFFFF, "insert": 0xFF63, "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55,
    "pagedown": 0xFF56, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54, "menu": 0xFF67,
    "shift": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3, "alt": 0xFFE9, "super": 0xFFEB, "meta": 0xFFEB,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}
_SIDES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


MAX_WATCH = 600  # seconds, all of one call's watches together
REST = 0.35  # a rule that fired waits this long: what it saw is still there
GLANCE = 0.25  # how often a watch checks the app is still in front
FILM, FILM_GAP = 6, 0.25  # small pictures of a watch's last moments, and the seconds between them
FROZEN = 3.0  # nothing moves for this long: the game is over
COLOURS = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink", "white", "grey", "black", "brown")


@dataclass(frozen=True)
class Rule:
    """`steps` run when every condition holds: (x, y, colour, whether it should be that colour)."""

    conditions: tuple[tuple[int, int, str, bool], ...]
    steps: tuple[Step, ...]  # none: stop watching


def colour(red: int, green: int, blue: int) -> str:
    """The everyday name of a colour, which a model reads off a picture far better than numbers."""
    hue, light, strong = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
    if light < 0.12:
        return "black"
    if light > 0.92:
        return "white"
    if strong < 0.15 or max(red, green, blue) - min(red, green, blue) < 24:
        return "grey"
    degrees = hue * 360
    if light < 0.35 and 15 <= degrees < 50:
        return "brown"
    for limit, name in ((15, "red"), (42, "orange"), (68, "yellow"), (165, "green"), (195, "cyan"), (255, "blue"),
                        (290, "purple"), (340, "pink")):
        if degrees < limit:
            return name
    return "red"


@dataclass(frozen=True)
class Step:
    verb: str
    numbers: tuple[int, ...] = ()
    keys: tuple[int, ...] = ()
    text: str = ""
    count: int = 1
    rules: tuple[Rule, ...] = ()


def keysym(char: str) -> int:
    code = ord(char)
    if char == "\n":
        return KEYS["enter"]
    if char == "\t":
        return KEYS["tab"]
    # Latin-1 characters are their own key symbols; the rest have a range.
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x01000000 + code


def _keys(name: str) -> tuple[int, ...]:
    parts = ["+"] if name == "+" else [p for p in name.lower().split("+") if p]
    out = []
    for part in parts:
        part = part.removeprefix("arrow")
        if part in KEYS:
            out.append(KEYS[part])
        elif len(part) == 1:
            out.append(keysym(part))
        else:
            raise DesktopError(f"No key called {part!r}.")
    if not out:
        raise DesktopError("press needs a key.")
    return tuple(out)


_CONDITION = re.compile(r"(?:x[ =]*)?(\d+)[ ,]+(?:y[ =]*)?(\d+) is (not )?(\w+)")


def _rule(line: str) -> Rule:
    condition, colon, action = line[2:].partition(":")
    if not colon:
        raise ValueError
    found = []
    for part in condition.split(" and "):
        match = _CONDITION.fullmatch(part.strip().lower())
        if not match:
            raise ValueError
        name = "grey" if match[4] == "gray" else match[4]
        if name not in COLOURS:
            raise DesktopError(f"Unknown colour {name!r}. Use {', '.join(COLOURS)}. Nothing was done.")
        found.append((*_place(int(match[1]), int(match[2])), name, not match[3]))
    if action.strip().lower() == "stop":
        return Rule(tuple(found), ())
    steps = tuple(parse(action.replace(";", "\n")))
    if any(s.verb == "watch" for s in steps):
        raise ValueError
    return Rule(tuple(found), steps)


def parse(steps: str) -> list[Step]:
    """The steps of a call, all understood before the first one runs."""
    out: list[Step] = []
    for line in steps.replace("\\n", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        verb, _, rest = line.partition(" ")
        verb, rest = verb.lower(), rest.strip()
        if verb == "if" and out and out[-1].verb == "watch":
            try:
                out[-1] = replace(out[-1], rules=(*out[-1].rules, _rule(line)))
            except ValueError:
                raise DesktopError(f"Can't read the rule {clean(line, 120)!r}. Write it like: "
                                   "if 500 700 is red and 200 700 is not red: press Up. Nothing was done.") from None
            continue
        words = rest.replace(",", " ").split()
        try:
            if verb in ("click", "double", "right", "middle", "move"):
                x, y = (int(float(w)) for w in words)
                out.append(Step(verb, _place(x, y)))
            elif verb in ("drag", "swipe"):
                a, b, c, d = (int(float(w)) for w in words)
                out.append(Step("drag", (*_place(a, b), *_place(c, d))))
            elif verb == "press":
                if len(words) not in (1, 2):
                    raise ValueError
                out.append(Step(verb, keys=_keys(words[0]), count=min(50, max(1, int(words[1]) if len(words) == 2 else 1))))
            elif verb == "hold":
                name, ms = words
                out.append(Step(verb, (min(5000, max(0, int(ms))),), keys=_keys(name)))
            elif verb == "type":
                if len(rest) > 1 and rest[0] == rest[-1] == '"':
                    rest = rest[1:-1]
                out.append(Step(verb, text=rest))
            elif verb == "scroll":
                out.append(Step(verb, _SIDES[words[0].lower()], count=min(30, max(1, int(words[1]) if len(words) > 1 else 3))))
            elif verb == "wait":
                out.append(Step(verb, (min(5000, max(0, int(words[0]))),)))
            elif verb == "watch":
                out.append(Step(verb, (int(min(MAX_WATCH - sum(s.numbers[0] for s in out if s.verb == "watch"), max(1, float(words[0])))),)))
            else:
                raise DesktopError(f"Unknown step {verb!r}. Use click, double, right, move, drag, press, hold, type, scroll, wait or watch.")
        except (ValueError, KeyError, IndexError):
            raise DesktopError(f"Can't read the step {clean(line, 80)!r}. Nothing was done.") from None
    if not out:
        raise DesktopError("No steps given.")
    if any(s.verb == "watch" and not s.rules for s in out):
        raise DesktopError("watch needs rules on the lines after it, like: if 500 700 is red: press Up. Nothing was done.")
    if len(out) > MAX_STEPS:
        raise DesktopError(f"Too many steps: at most {MAX_STEPS} at once. Nothing was done.")
    return out


def _place(x: int, y: int) -> tuple[int, int]:
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise DesktopError(f"{x} {y} is off the screen: places go from 0 to 1000. Nothing was done.")
    return x, y


class Hands:
    """The mouse, the keyboard and the picture, on whichever desktop this is."""

    def __init__(self, desktop: Desktop, token_file: Path | None, screen: Any = None, kwin: Any = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.desktop = desktop
        self._token_file = token_file
        self._screen = screen
        self._kwin = kwin
        self._sleep = sleep
        self._pressed: list[tuple[str, Any]] = []
        self._cursor: tuple[float, float] | None = None
        self._fired: list[int] = []
        self.film: bytes | None = None  # how the last watch ended, for a model that saw none of it

    @property
    def check(self) -> Callable[[], None]:
        return self.desktop.bus.check

    def _open(self) -> Any:
        if self._screen is not None and not self._screen.alive:
            self.close()
        if self._screen is None:
            if os.environ.get("XDG_SESSION_TYPE") == "x11" or not os.environ.get("WAYLAND_DISPLAY"):
                from pos.desktop.x11 import X11

                self._screen = X11(lambda: self.check())
            else:
                from pos.desktop.portal import Portal

                self._screen = Portal(self._token_file, lambda: self.check())
            try:
                self._kwin = KWin()
            except (DesktopError, OSError, TimeoutError):
                self._kwin = None  # not KDE
        return self._screen

    def close(self) -> None:
        for part in (self._screen, self._kwin):
            if part is not None:
                part.close()
        self._screen = self._kwin = self._cursor = None

    # -- the picture --------------------------------------------------------------

    def look(self) -> tuple[bytes, str]:
        """The screen as a JPEG, and a line about what is in front."""
        screen = self._open()
        picture = screen.screen.latest()
        front, _ = self._windows()
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=JPEG_QUALITY)
        where = f'In front: "{clean(front.title, 100)}" ({front.app}).' if front else "In front: unknown."
        return out.getvalue(), where

    def _settle(self, screen: Any) -> None:
        deadline = time.monotonic() + SETTLE
        while time.monotonic() < deadline:
            self.check()
            if not screen.screen.wait_news(screen.screen.count, STILL):
                return

    # -- which window gets it ---------------------------------------------------------

    def _windows(self, points: list[tuple[float, float]] | None = None, activate: str = "") -> tuple[Window | None, list]:
        """The window in front, and those under `points` (shares of the screen)."""
        if self._kwin is not None:
            ox, oy = self._screen.origin
            w, h = self._screen.size
            return self._kwin.look([(ox + x * w, oy + y * h) for x, y in points or []], activate)
        for app in self.desktop.bus.apps():
            for window in self.desktop.bus.windows(app):
                if "active" in window.states:
                    return Window(window.name, app.name or app.process, app.pid), [None] * len(points or [])
        return None, [None] * len(points or [])

    def _belongs(self, window: Window | None, app: str) -> bool:
        wanted = app.strip().lower()
        return bool(window and wanted and (wanted in window.app.lower() or wanted in clean(window.title).lower()))

    def _refuse(self, window: Window, app: str) -> None:
        if is_pos_title(window.title):
            raise DesktopError("That is pos's own window, which is off limits.")
        if guard.is_blocked(window.app, window.title):
            raise DesktopError("That window is off limits: pos never uses password managers or permission dialogs.")
        # Judged by the real window: the call may have named it by its title.
        if guard.is_terminal(window.app) and not guard.is_terminal(app):
            raise DesktopError(f'That is a terminal. Pass app="{window.app}", so the user is asked.')

    def _receiver(self, app: str, point: tuple[float, float] | None) -> None:
        """Refuses unless the step would reach `app`."""
        front, under = self._windows([point] if point else [])
        target = under[0] if point and self._kwin is not None else front
        if target is None:
            if self._kwin is not None:
                raise DesktopError("There is no window there.")
            raise DesktopError("pos can't tell which window is in front, so nothing was done.")
        self._refuse(target, app)
        if not self._belongs(target, app):
            raise DesktopError(f'That would go to "{clean(target.title, 60)}" ({target.app}), not {app}. Nothing more was done.')
        if point and self._kwin is None:
            self._no_pos_in_sight()
        if point:
            self._not_the_bubble(point)
            self._costly(target, point)

    def _bubble(self) -> dict[str, Any] | None:
        """Where pos's bubble is: on KDE it floats above the windows and is not one of them."""
        if self._token_file is None:
            return None
        try:
            place = json.loads(self._token_file.parent.with_name("bubble-rect.json").read_text(encoding="utf-8"))
            os.kill(int(place["pid"]), 0)  # one that was killed leaves the file behind
            return {k: float(place[k]) for k in ("x", "y", "width", "height")}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _not_the_bubble(self, point: tuple[float, float]) -> None:
        place = self._bubble()
        if place is None:
            return
        x, y = (o + p * s for o, p, s in zip(self._screen.origin, point, self._screen.size, strict=True))
        if place["x"] <= x <= place["x"] + place["width"] and place["y"] <= y <= place["y"] + place["height"]:
            raise DesktopError("pos's own bubble covers that place, and it is off limits. Ask the user to drag it aside.")

    def _no_pos_in_sight(self) -> None:
        """Without KWin a click may land in any window that shows."""
        for app in self.desktop.bus.apps():
            if not (app.name == "pos-bubble" and self._bubble()) and any(is_pos_title(w.name) for w in self.desktop.bus.windows(app)):
                raise DesktopError("Ask the user to close or minimise the pos page first; the bubble is enough.")

    def _costly(self, window: Window, point: tuple[float, float]) -> None:
        if self._kwin is None:
            return  # nobody says where the window starts
        x, y = (o + p * s - w for o, p, s, w in zip(self._screen.origin, point, self._screen.size, window.origin, strict=True))
        name = self.desktop.name_at(window.pid, x, y)
        if name and guard.is_costly(name):
            raise DesktopError(f'That is "{name}". Use desktop_snapshot and desktop_click for it, so the user is asked.')

    def _users_mouse(self) -> None:
        """Stops when the user moved the mouse since pos last did."""
        where = getattr(self._kwin, "cursor", None)
        if self._cursor and where and max(abs(a - b) for a, b in zip(self._cursor, where, strict=True)) > MOVED:
            raise DesktopError("The user took the mouse. Stop here and ask before going on.")

    # -- doing ------------------------------------------------------------------------

    def do(self, app: str, steps: str) -> tuple[bytes, str]:
        todo = parse(steps)
        screen = self._open()
        self.check()
        front, _ = self._windows()
        if not self._belongs(front, app):
            front, _ = self._windows(activate=app)
            self._sleep(0.2)
            if self._kwin is None and not self._belongs(front, app):
                raise DesktopError(f"{app} isn't in front. Ask the user to click it, then try again.")
        self._cursor, self._fired, self.film = None, [], None
        done, problem, end = 0, "", time.monotonic() + MAX_SECONDS
        try:
            for step in todo:
                if time.monotonic() > end:
                    problem = "Out of time for one call."
                    break
                if step.verb == "watch":
                    end += self._watch(screen, app, step)
                else:
                    self._one(screen, app, step)
                done += 1
        except DesktopError as e:
            from pos.desktop.atspi import Stopped

            if isinstance(e, Stopped):
                raise
            problem = str(e)
        finally:
            self._release(screen)
        self._settle(screen)
        picture, where = self.look()
        said = f"Did {done} of {len(todo)} steps." if problem else f"Did {done} step{'s' * (done != 1)}."
        if self._fired:
            said += " Rules used: " + ", ".join(f"{i + 1}. {n} times" for i, n in enumerate(self._fired)) + "."
        return picture, f"{'Error: ' + problem + ' ' if problem else ''}{said} {where}"

    def _one(self, screen: Any, app: str, step: Step) -> None:
        self.check()
        if step.verb == "wait":
            self._pause(step.numbers[0] / 1000)
            return
        at = (step.numbers[0] / 1000, step.numbers[1] / 1000) if len(step.numbers) in (2, 4) and step.verb != "scroll" else None
        self._receiver(app, at)
        self._users_mouse()
        if at:
            self._move(screen, *at)
        if step.verb in ("click", "right", "middle", "double"):
            button = step.verb if step.verb in ("right", "middle") else "left"
            for _ in range(2 if step.verb == "double" else 1):
                self._down(screen, "button", button)
                self._sleep(KEY_DOWN)
                self._release(screen)
                self._sleep(KEY_GAP)
        elif step.verb == "drag":
            x2, y2 = step.numbers[2] / 1000, step.numbers[3] / 1000
            self._receiver(app, (x2, y2))
            self._down(screen, "button", "left")
            for i in range(1, 9):
                self._move(screen, at[0] + (x2 - at[0]) * i / 8, at[1] + (y2 - at[1]) * i / 8)
                self._sleep(0.015)
            self._release(screen)
        elif step.verb == "scroll":
            for _ in range(step.count):
                self.check()
                screen.scroll(*step.numbers)
                self._sleep(0.01)
        elif step.verb in ("press", "hold"):
            for n in range(step.count):
                if n and n % 5 == 0:
                    self._receiver(app, None)
                self.check()
                for key in step.keys:
                    self._down(screen, "key", key)
                self._pause(step.numbers[0] / 1000 if step.verb == "hold" else KEY_DOWN)
                self._release(screen)
                self._sleep(KEY_GAP)
        elif step.verb == "type":
            for n, char in enumerate(step.text):
                if n % 20 == 0:
                    self._receiver(app, None)  # a dialog may have taken the keyboard
                self.check()
                self._down(screen, "key", keysym(char))
                self._release(screen)
                self._sleep(0.004)

    def _watch(self, screen: Any, app: str, step: Step) -> float:
        """Acts on the rules until the time is up; returns how long that took."""
        started = time.monotonic()
        self._fired = [0] * len(step.rules)
        rested = [0.0] * len(step.rules)
        film: deque[Any] = deque(maxlen=FILM)
        try:
            self._follow(screen, app, step, rested, film)
        finally:
            if film:
                self.film = _strip(list(film))
        return time.monotonic() - started

    def _follow(self, screen: Any, app: str, step: Step, rested: list[float], film: deque[Any]) -> None:
        started = news = time.monotonic()
        seen, glanced, filmed = -1, 0.0, 0.0
        while (now := time.monotonic()) < started + step.numbers[0]:
            self.check()
            if now - glanced >= GLANCE:
                self._receiver(app, None)  # else it would go on watching whatever came in front
                glanced = now
            if not screen.screen.wait_news(seen, 0.1):
                if now - news > FROZEN:
                    break
                continue
            news, seen = now, screen.screen.count
            picture = screen.screen.latest()
            if now - filmed >= FILM_GAP:
                film.append(picture)
                filmed = now
            for i, rule in enumerate(step.rules):
                if now < rested[i] or not all((_patch(picture, x, y) == name) is wanted for x, y, name, wanted in rule.conditions):
                    continue
                self._fired[i] += 1
                rested[i] = now + REST
                if not rule.steps:
                    return
                for one in rule.steps:
                    self._one(screen, app, one)
                break  # the picture is old now

    def _pause(self, seconds: float) -> None:
        while seconds > 0:
            self.check()
            self._sleep(min(seconds, 0.05))
            seconds -= 0.05

    def _move(self, screen: Any, x: float, y: float) -> None:
        screen.move(x, y)
        self._cursor = (screen.origin[0] + x * (screen.size[0] - 1), screen.origin[1] + y * (screen.size[1] - 1))

    def _down(self, screen: Any, kind: str, what: Any) -> None:
        self._pressed.append((kind, what))  # first, so a failure in between still lets go
        getattr(screen, kind)(what, True)

    def _release(self, screen: Any) -> None:
        while self._pressed:
            kind, what = self._pressed.pop()
            getattr(screen, kind)(what, False)


def _strip(pictures: list[Any]) -> bytes:
    """Pictures side by side, three to a row, oldest first."""
    from PIL import Image

    w, h = (max(1, n // 2) for n in pictures[0].size)
    sheet = Image.new("RGB", (w * min(3, len(pictures)), h * ((len(pictures) + 2) // 3)))
    for i, picture in enumerate(pictures):
        sheet.paste(picture.resize((w, h)), (i % 3 * w, i // 3 * h))
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _patch(picture: Any, x: int, y: int) -> str:
    """The colour of a small square around a place."""
    px, py = (min(n - 1, v * n // 1000) for v, n in zip((x, y), picture.size, strict=True))
    small = picture.crop((max(0, px - 2), max(0, py - 2), min(picture.width, px + 3), min(picture.height, py + 3))).resize((1, 1), 4)
    return colour(*small.getpixel((0, 0)))


# -- opening apps ---------------------------------------------------------------------


def _entries() -> dict[str, tuple[str, str]]:
    """Installed apps: lower-case name -> (desktop file id, name)."""
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    places = [home, *shared.split(":"), "/var/lib/flatpak/exports/share", f"{home}/flatpak/exports/share", "/var/lib/snapd/desktop"]
    found: dict[str, tuple[str, str]] = {}
    for place in dict.fromkeys(places):
        for file in sorted(Path(place, "applications").rglob("*.desktop")):
            try:
                text = file.read_text(encoding="utf-8", errors="replace").split("\n[", 1)[0]
            except OSError:
                continue
            name = re.search(r"^Name=(.+)$", text, re.M)
            if name and not re.search(r"^(NoDisplay|Hidden)=true", text, re.M | re.I):
                found.setdefault(name[1].strip().lower(), (file.stem, name[1].strip()))
    return found


def find_app(wanted: str) -> tuple[str, str]:
    """The installed app the words mean: (desktop file id, name)."""
    apps, words = _entries(), wanted.strip().lower()
    by_id = {i.lower(): (i, n) for i, n in apps.values()}
    exact = apps.get(words) or by_id.get(words) or next((v for k, v in by_id.items() if k.rsplit(".", 1)[-1] == words), None)
    if exact:
        return exact
    near = [v for k, v in apps.items() if words and re.search(rf"\b{re.escape(words)}\b", k)]
    if len(near) == 1:
        return near[0]
    if near:
        raise DesktopError(f"Several apps match {wanted!r}: {', '.join(sorted(n for _, n in near)[:8])}. Pick one.")
    raise DesktopError(f"No installed app is called {wanted!r}.")
