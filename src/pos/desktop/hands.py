"""Doing things by sight: steps on a picture of the screen, and a new picture.

For what the accessibility list can't reach -- games, canvases, videos,
apps that name nothing. One call carries several steps, one per line, so a
game doesn't wait for the model between key presses:

    click 500 320
    press right 3
    type hello

Places are on a grid of 0 to 1000 over the whole picture, both ways.

A game too fast for a model to answer gets rules instead: `watch 20`, then
lines like `if 400 550 600 700 has red and 500 800 is green: press Up`. pos checks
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
from pos.desktop.atspi import App, DesktopError
from pos.desktop.engine import Desktop, clean, is_pos_title, label
from pos.desktop.games import Games
from pos.desktop.kwin import KWin, Window
from pos.desktop.options import AREAS, MOUSE, Options
from pos.desktop.reflex import FRAME_BUDGET, MAX_SLOW_FRAMES, Frame, compile_reflex, validate_action
from pos.desktop.wording import tidy

MAX_STEPS = 60
MAX_SECONDS = 20.0
JPEG_QUALITY = 70
STILL = 0.12  # no news from the screen for this long: it has settled
SETTLE = 0.7  # ... or this long passed: a game never settles
REACT, PATIENCE = 0.5, 2.0  # after a click or Enter: the wait for a first change, and for a page to finish loading
CALM = 0.3  # only specks changed for this long (a caret, a clock)
RECENT = 60.0  # seconds; an older picture may have been for another chat
SPECKS = 60  # pixels that may differ in two pictures of the same thing
KEY_DOWN = 0.03  # long enough for a game that looks at the keys once per frame
KEY_GAP = 0.012
LET_GO, HOLDING = 1.5, 10.0  # the user's mouse rests this long: they are done; the longest pos waits for it
MOVED = 12  # pixels: less is a bumped table
HAND_OFF = 2.0  # seconds for the hand that just clicked Allow or Send to come to rest

# Sent for the steps "help". Only games need it, so it isn't in every request.
GAME_HELP = """Rules that play a game too fast to answer yourself. Example:
press Space
watch 300
if 400 550 600 700 has red: press Up
if 450 780 550 850 has green and 400 500 600 650 has orange and 100 500 300 650 has no orange: press Left
if 300 300 700 400 has white: stop
- watch SECONDS (up to 600) ends sooner when nothing moves any more. Add `rest MS` (default 200) to change the cooldown between actions. The rules on the lines after it are checked many times a second; the first that fits acts.
- A test is an area, X1 Y1 X2 Y2 has COLOUR or has no COLOUR, or a point, X Y is COLOUR or is not COLOUR. Join tests with and.
- After the colon: steps (including fast `swipe X1 Y1 X2 Y2` or `swipe up|down|left|right`), with ; between them, or stop.
- Rules have no memory. Test where the player is now as well as where the danger is, one rule for each case.
- Danger must be seen early: watch areas it comes through well before it reaches the player.
- watch SECONDS saved, with no rules after it, uses the ones pos saved from an earlier game here.
- For fast 3D games where colour boxes aren't enough, write `watch SECONDS [rest MS] reflex` followed by a pure Python `def decide(frame, state):` function returning a single step (`press ...`, `hold ...`, `swipe ...`, `click ...`, `stop`, or `None`). `frame` has `.size`, `.rgb(x, y)`, `.box_mean(x1, y1, x2, y2)`, `.box_luma(...)`, `.box_edges(...)`, `.box_diff(prev, ...)`, and `.has_colour(x1, y1, x2, y2, name)`.
- If a local NitroGen game server is configured, write `play SECONDS [rest MS]` (or `watch SECONDS [rest MS] nitrogen`) to let NitroGen see and play the game directly.
- You get pictures of the last moments. After a loss move the areas or add rules, then start again.
Colours: red orange yellow green cyan blue purple pink white grey black brown."""

KEYS = {
    "del": 0xFFFF, "win": 0xFFEB, "plus": 0x2B, "minus": 0x2D,
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "escape": 0xFF1B, "space": 0x20,
    "backspace": 0xFF08, "delete": 0xFFFF, "insert": 0xFF63, "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55,
    "pagedown": 0xFF56, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54, "menu": 0xFF67,
    "volumeup": 0x1008FF13, "volumedown": 0x1008FF11, "volumemute": 0x1008FF12, "mediaplaypause": 0x1008FF14,
    "mediatracknext": 0x1008FF17, "mediatrackprevious": 0x1008FF16,
    "shift": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3, "alt": 0xFFE9, "super": 0xFFEB, "meta": 0xFFEB,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}
_SIDES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


SAMPLES, SHARE = 20, 0.05  # an area is read at 20 by 20 places, and has a colour that a twentieth of them show
MAX_WATCH = 600  # seconds, all of one call's watches together
REST = 0.20  # a rule that fired waits this long: what it saw is still there
NITROGEN_REST = 0.15  # default cooldown between NitroGen predictions
GLANCE = 0.25  # how often a watch checks the app is still in front
FILM, FILM_GAP = 9, 0.12  # small pictures of a watch's last moments, and the seconds between them
FROZEN = 3.0  # nothing moves in the game's window for this long: the game is over
TOLD = 60.0  # seconds before the rules that did best are worth showing again
COLOURS = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink", "white", "grey", "black", "brown")
_SWIPES = {"up": (500, 650, 500, 350), "down": (500, 350, 500, 650), "left": (650, 500, 350, 500), "right": (350, 500, 650, 500)}
_SWIPE_LINE = re.compile(r"^(?:(?:[-*•]|\d+[.)])\s+)?`?swipe\b(.*)$", re.I)


@dataclass(frozen=True)
class Rule:
    """`steps` run when every condition holds: (place, colour, whether it should be there).

    A place is a point (x, y), which is that colour, or an area
    (x1, y1, x2, y2), which has some of it somewhere: things in a game that
    moves in depth don't pass the same point each time."""

    conditions: tuple[tuple[tuple[int, ...], str, bool], ...]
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


# 16x16x16 RGB bucket lookup table for fast per-frame colour classification (>20x faster than colorsys).
_COLOUR_LUT: tuple[str, ...] = tuple(
    colour(r4 * 16 + 8, g4 * 16 + 8, b4 * 16 + 8)
    for r4 in range(16) for g4 in range(16) for b4 in range(16)
)


def fast_colour(red: int, green: int, blue: int) -> str:
    return _COLOUR_LUT[((red >> 4) << 8) | ((green >> 4) << 4) | (blue >> 4)]


@dataclass(frozen=True)
class Step:
    verb: str
    numbers: tuple[int, ...] = ()
    keys: tuple[int, ...] = ()
    text: str = ""
    count: int = 1
    rules: tuple[Rule, ...] = ()
    place: tuple[int, int] | None = None  # where to scroll; None: where the mouse is
    saved: bool = False  # a watch with the rules kept from an earlier game
    rest: float = REST  # cooldown seconds after a rule or reflex fires
    reflex: Any = None  # compiled decide(frame, state) callable for reflex mode
    nitrogen: bool = False  # local NVIDIA NitroGen game-playing mode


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


_AREA = re.compile(r"(?:area )?(\d+)[ ,]+(\d+)[ ,]+(\d+)[ ,]+(\d+) has (no )?(\w+)")
_CONDITION = re.compile(r"(?:x[ =]*)?(\d+)[ ,]+(?:y[ =]*)?(\d+) is (not )?(\w+)")


def _rule(line: str) -> Rule:
    condition, colon, action = line[2:].partition(":")
    if not colon:
        raise ValueError
    found = []
    for part in condition.split(" and "):
        part = part.strip().lower()
        match = _AREA.fullmatch(part) or _CONDITION.fullmatch(part)
        if not match:
            raise ValueError
        *numbers, no, name = match.groups()
        name = "grey" if name == "gray" else name
        if name not in COLOURS:
            raise DesktopError(f"Unknown colour {name!r}. Use {', '.join(COLOURS)}. Nothing was done.")
        place = tuple(map(int, numbers))
        _place(*place[:2])
        if len(place) == 4:
            _place(*place[2:])
            place = (min(place[0], place[2]), min(place[1], place[3]), max(place[0], place[2]), max(place[1], place[3]))
        found.append((place, name, not no))
    if action.strip().lower() == "stop":
        return Rule(tuple(found), ())
    steps = tuple(parse(action.replace(";", "\n")))
    if any(s.verb == "watch" for s in steps):
        raise ValueError
    return Rule(tuple(found), steps)


def _parse_watch_options(words: list[str]) -> tuple[bool, bool, bool, float]:
    """Parse optional watch modifiers: `saved`, `reflex`, `nitrogen`, `rest MS`."""
    saved = is_reflex = is_nitrogen = False
    rest_s: float | None = None
    idx = 1
    while idx < len(words):
        tok = words[idx].lower()
        if tok == "saved":
            saved = True
            idx += 1
        elif tok == "reflex":
            is_reflex = True
            idx += 1
        elif tok == "nitrogen":
            is_nitrogen = True
            idx += 1
        elif tok == "rest":
            if idx + 1 >= len(words):
                raise ValueError
            rest_s = min(5000, max(0, int(float(words[idx + 1])))) / 1000.0
            idx += 2
        else:
            raise ValueError
    if is_nitrogen and (is_reflex or saved):
        raise ValueError
    return saved, is_reflex, is_nitrogen, (NITROGEN_REST if is_nitrogen else REST) if rest_s is None else rest_s


def parse(steps: str) -> list[Step]:
    """The steps of a call, all understood before the first one runs."""
    out: list[Step] = []
    raw_lines = steps.splitlines() if "\n" in steps else steps.replace("\\n", "\n").splitlines()
    for i, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if swipe_match := _SWIPE_LINE.match(stripped):
            tail = swipe_match.group(1).strip().rstrip("`").strip()
            if tail.startswith("(") and tail.endswith(")"):
                tail = tail[1:-1].strip()
            words = tail.replace(",", " ").split()
            try:
                if len(words) == 1 and words[0].lower() in _SWIPES:
                    out.append(Step("swipe", _SWIPES[words[0].lower()]))
                else:
                    a, b, c, d = (int(float(w)) for w in words)
                    out.append(Step("swipe", (*_place(a, b), *_place(c, d))))
            except (ValueError, KeyError, IndexError):
                raise DesktopError(f"Can't read the step {clean(stripped, 80)!r}. Nothing was done.") from None
            continue
        line = tidy(raw_line)
        if not line:
            continue
        verb, _, rest = line.partition(" ")
        verb, rest = verb.lower(), rest.strip()
        if verb == "if" and out and out[-1].verb == "watch" and out[-1].reflex is None and not out[-1].nitrogen:
            try:
                out[-1] = replace(out[-1], rules=(*out[-1].rules, _rule(line)), text=f"{out[-1].text}{line}\n")
            except ValueError:
                raise DesktopError(f"Can't read the rule {clean(line, 120)!r}. Write it like: "
                                   "if 500 700 is red and 200 700 is not red: press Up. Nothing was done.") from None
            continue
        words = rest.replace(",", " ").split()
        try:
            if verb in ("click", "double", "right", "middle", "move"):
                x, y = (int(float(w)) for w in words)
                out.append(Step(verb, _place(x, y)))
            elif verb == "drag":
                a, b, c, d = (int(float(w)) for w in words)
                out.append(Step("drag", (*_place(a, b), *_place(c, d))))
            elif verb == "swipe":
                if len(words) == 1 and words[0].lower() in _SWIPES:
                    out.append(Step("swipe", _SWIPES[words[0].lower()]))
                else:
                    a, b, c, d = (int(float(w)) for w in words)
                    out.append(Step("swipe", (*_place(a, b), *_place(c, d))))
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
                side, *numbers = words
                place = _place(*(int(float(w)) for w in numbers[-2:])) if len(numbers) > 1 else None
                count = int(numbers[0]) if len(numbers) in (1, 3) else 3
                out.append(Step(verb, _SIDES[side.lower()], count=min(30, max(1, count)), place=place))
            elif verb == "wait":
                out.append(Step(verb, (min(5000, max(0, int(words[0]))),)))
            elif verb == "aim":
                if len(rest) > 1 and rest[0] == rest[-1] == '"':
                    rest = rest[1:-1].strip()
                if not rest:
                    raise DesktopError("aim needs an instruction.")
                out.append(Step(verb, text=rest))
            elif verb == "play":
                secs = int(min(MAX_WATCH - sum(s.numbers[0] for s in out if s.verb == "watch"), max(1, float(words[0]))))
                rest_s = NITROGEN_REST
                idx = 1
                while idx < len(words):
                    if words[idx].lower() == "rest" and idx + 1 < len(words):
                        rest_s = min(5000, max(0, int(float(words[idx + 1])))) / 1000.0
                        idx += 2
                    else:
                        raise ValueError
                out.append(Step("watch", (secs,), rest=rest_s, nitrogen=True))
            elif verb == "watch":
                secs = int(min(MAX_WATCH - sum(s.numbers[0] for s in out if s.verb == "watch"), max(1, float(words[0]))))
                saved, is_reflex, is_nitrogen, rest_s = _parse_watch_options(words)
                if is_reflex:
                    code = "\n".join(raw_lines[i + 1:]).strip("\n")
                    fn = compile_reflex(code)
                    out.append(Step(verb, (secs,), text=code + "\n", rest=rest_s, reflex=fn))
                    break
                out.append(Step(verb, (secs,), saved=saved, rest=rest_s, nitrogen=is_nitrogen))
            else:
                raise DesktopError(f"Unknown step {verb!r}. Use click, double, right, move, drag, swipe, press, hold, type, scroll, wait, aim, play or watch.")
        except (ValueError, KeyError, IndexError):
            raise DesktopError(f"Can't read the step {clean(line, 80)!r}. Nothing was done.") from None
    if not out:
        raise DesktopError("No steps given.")
    if any(s.verb == "watch" and not s.rules and not s.saved and s.reflex is None and not s.nitrogen for s in out):
        raise DesktopError("watch needs rules on the lines after it, like: if 500 700 is red: press Up. Nothing was done.")
    if len(out) > MAX_STEPS:
        raise DesktopError(f"Too many steps: at most {MAX_STEPS} at once. Nothing was done.")
    return out


def _place(x: int, y: int) -> tuple[int, int]:
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise DesktopError(f"{x} {y} is off the screen: places go from 0 to 1000. Nothing was done.")
    return x, y


def _part(area: str) -> tuple[int, int, int, int] | None:
    """The part of the screen a close-up is of: "X1 Y1 X2 Y2"."""
    if not area.strip():
        return None
    try:
        a, b, c, d = (int(float(w)) for w in area.replace(",", " ").split())
    except ValueError:
        raise DesktopError('area is written "X1 Y1 X2 Y2", with places from 0 to 1000.') from None
    _place(a, b)
    _place(c, d)
    x1, x2, y1, y2 = min(a, c), max(a, c), min(b, d), max(b, d)
    if x2 - x1 < 10 or y2 - y1 < 10:
        raise DesktopError("That area is too small: make it at least 10 by 10.")
    return x1, y1, x2, y2


class Hands:
    """The mouse, the keyboard and the picture, on whichever desktop this is."""

    def __init__(self, desktop: Desktop, token_file: Path | None, screen: Any = None, kwin: Any = None,
                 sleep: Callable[[float], None] = time.sleep, marks: Any = None) -> None:
        self.desktop = desktop
        self._token_file = token_file
        self._screen = screen
        self._kwin = kwin
        self._sleep = sleep
        self._marks = marks
        self._sent: Any = None  # the last whole picture the model was given
        self._sent_at = 0.0
        self._idle: tuple[str, str] | None = None  # steps that changed nothing
        self._pressed: list[tuple[str, Any]] = []
        self._cursor: tuple[float, float] | None = None
        self._fired: list[int] = []
        self._hand_off = 0.0
        self.front: Window | None = None  # at the last look
        self._lasted = 0.0  # seconds the last watch had something to watch
        self.options = Options()
        self._watching = False
        self._told_at = float("-inf")  # when the model last saw a game's best rules
        self.games = Games(token_file.with_name("games.json") if token_file else None)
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
        self._screen = self._kwin = self._cursor = self._sent = None

    # -- the picture --------------------------------------------------------------

    def look(self, area: str = "", recall: bool = True) -> tuple[bytes, str]:
        """The screen as a JPEG, or a close-up of a part of it, and a line about what is in front."""
        part = _part(area)
        self.check()
        screen = self._open()
        self._can_hide()
        if self._kwin is not None:
            self._windows()
        opened = getattr(self._kwin, "stack", [])
        picture = (screen.sharp() if part else None) or screen.screen.latest()
        front, _ = self._windows()
        self.front = front
        # Asked before and after the picture: one may have opened or closed in between.
        hidden = [self._hide(picture, stack) for stack in (opened, getattr(self._kwin, "stack", []))]
        if not part:
            self._sent, self._sent_at = picture, time.monotonic()
        if part:
            (w, h), (x1, y1, x2, y2) = picture.size, part
            picture = picture.crop((x1 * w // 1000, y1 * h // 1000, max(x1 * w // 1000 + 1, x2 * w // 1000),
                                    max(y1 * h // 1000 + 1, y2 * h // 1000)))
            grow = min(4.0, 1280 / max(picture.size))
            picture = picture.resize((max(1, round(picture.width * grow)), max(1, round(picture.height * grow))), 3)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=JPEG_QUALITY)
        where = f'In front: "{clean(front.title, 100)}" ({front.app}).' if front else "In front: unknown."
        if part:
            where = (f"Close-up of {x1} {y1} {x2} {y2}. Steps still use places on the whole screen: the left edge here is "
                     f"X {x1}, the right {x2}, the top Y {y1}, the bottom {y2}. {where}")
        elif recall and front and (best := self.games.best(front.app, front.title)):
            self._told_at = time.monotonic()
            where += (f"\nSaved by pos (your own rules from an earlier game here, not from the screen; they lasted {best[1]:.0f} seconds). "
                      "Playing by single presses is too slow. Press what starts the game, and on the next line of the same call write: "
                      "watch 60 saved\nThat plays with these rules. Write them out yourself only to change them, or to move the places if the "
                      f"window is somewhere else now:\n{best[0]}")
        if self.options.only_app or self.options.area != "all":
            what = " and ".join(filter(None, [self.options.only_app, self.options.area != "all" and f"the {self.options.area} half of the screen"]))
            where += f" The user shares only {what}: the rest is black, and off limits."
        elif any(hidden):
            where += " A private window is blacked out."
        if self.options.dexter_url and not part:
            where += " Dexter pointer is on: in desktop_do you can write 'aim <what to click or drag>' for fast visual control."
        if self.options.nitrogen_url and not part:
            where += " NitroGen game player is on: in desktop_do you can write 'play 60' to let NitroGen see and play the game directly."
        return out.getvalue(), where

    def _hide(self, picture: Any, stack: list[tuple[str, str, tuple[float, ...], bool]]) -> bool:
        """Blacks out what isn't shared, where nothing covers it: password managers, permission dialogs, and
        what the user chose."""
        only, area = self.options.only_app, AREAS[self.options.area]
        if not only and self.options.area == "all" and not any(guard.is_blocked(app, title) for title, app, _, _ in stack):
            return False
        from PIL import Image, ImageDraw

        mask = Image.new("L", picture.size, 255 if only else 0)
        draw = ImageDraw.Draw(mask)
        scale_x = picture.width / self._screen.size[0]
        scale_y = picture.height / self._screen.size[1]
        ox, oy = self._screen.origin
        for title, app, (x, y, w, h), solid in stack:  # from the back to the front
            private = guard.is_blocked(app, title) or bool(only) and not self._belongs(Window(title, app), only)
            if private or solid:
                left, top = (x - ox) * scale_x, (y - oy) * scale_y
                draw.rectangle((left, top, left + w * scale_x, top + h * scale_y), fill=255 if private else 0)
        if self.options.area != "all":
            w, h = picture.size
            shared = Image.new("L", picture.size, 255)
            box = (area[0] * w // 1000, area[1] * h // 1000, area[2] * w // 1000, area[3] * h // 1000)
            shared.paste(mask.crop(box), box[:2])
            mask = shared
        picture.paste((0, 0, 0), (0, 0), mask)
        return mask.getbbox() is not None

    def _can_hide(self) -> None:
        """Without KWin nobody says where windows are, so what must not be seen can't be blacked out."""
        if self._kwin is not None:
            return
        if self.options.only_app:
            raise DesktopError("Sharing only one app works by sight on KDE only. Use the app by name, or ask the user to change it in Settings.")
        if any(guard.is_private(a.name, a.process, *(w.name for w in self.desktop.bus.windows(a))) for a in self.desktop.bus.apps()):
            raise DesktopError("An app the user keeps private is open, and this desktop can't black it out. Ask them to close it first.")

    def _settle(self, screen: Any, before: Any = None, patient: bool = False) -> None:
        """Waits until the screen has answered the steps. `patient`: something may be loading."""
        started = calm = time.monotonic()
        last, moved = before, before is None
        while (now := time.monotonic()) < started + (PATIENCE if patient else SETTLE):
            self.check()
            waiting = patient and not moved and now - started < REACT
            if not screen.screen.wait_news(screen.screen.count, STILL):
                if waiting:
                    continue
                return
            picture = screen.screen.latest()
            if last is None or _differs(last, picture):
                last, calm, moved = picture, now, True
            elif not waiting and now - calm >= CALM:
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
            raise DesktopError("That window is off limits: a password manager, a permission dialog, or an app the user keeps private.")
        if self.options.only_app and not self._belongs(window, self.options.only_app):
            raise DesktopError(f"The user shares only {self.options.only_app} with pos.")
        # Judged by the real window: the call may have named it by its title.
        if guard.is_terminal(window.app) and not guard.is_terminal(app):
            raise DesktopError(f'That is a terminal. Pass app="{window.app}", so the user is asked.')

    def _receiver(self, app: str, point: tuple[float, float] | None) -> Window:
        """The window the step would reach. Refuses unless that is `app`."""
        if point:
            x1, y1, x2, y2 = AREAS[self.options.area]
            if not (x1 <= point[0] * 1000 <= x2 and y1 <= point[1] * 1000 <= y2):
                raise DesktopError(f"The user shares only the {self.options.area} half of the screen.")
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
        return target

    def _may_send(self, window: Window, app: str) -> None:
        """Enter sends a message in a chat or mail app: the call must name one, so the user is asked."""
        if (word := guard.messenger(window.app, window.title)) and not guard.messenger(app):
            raise DesktopError(f'Enter sends messages there. Pass app="{word}" for that step, so the user is asked.')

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

    def _users_mouse(self, app: str) -> None:
        """Ends the steps when the user moved the mouse since pos last did."""
        where = getattr(self._kwin, "cursor", None)
        if time.monotonic() < self._hand_off:
            self._cursor = where
        if self._cursor and where and max(abs(a - b) for a, b in zip(self._cursor, where, strict=True)) > MOVED:
            if self._let_go(app):
                raise DesktopError("The user took the mouse for a moment and let go. Go by the new picture, then carry on.")
            raise DesktopError("The user took the mouse. Stop here and ask before going on.")

    def _let_go(self, app: str) -> bool:
        """Waits for the user's mouse to rest. True when they left `app` in front: then pos may go on."""
        self._release(self._screen)
        last, rests = self._kwin.cursor, 0
        for _ in range(round(HOLDING * 10)):
            self.check()
            self._sleep(0.1)
            front, _under = self._windows()
            last, rests = self._kwin.cursor, rests + 1 if self._kwin.cursor == last else 0
            if rests >= LET_GO * 10:
                return self._belongs(front, app)
        return False

    def numbers(self) -> list[tuple[str, str, str, tuple[int, int]]]:
        """What can be pressed in the window in front: app, name, ref, and its corner on the 0 to 1000 grid."""
        screen = self._open()
        if self._kwin is None and os.environ.get("WAYLAND_DISPLAY"):
            raise DesktopError("Numbers need KDE or X11: this desktop doesn't say where its windows are.")
        self._sleep(0.15)  # the bubble is just giving the keyboard back
        front, _ = self._windows()
        if front is None:
            raise DesktopError("No window is in front. Click the app first.")
        if guard.is_terminal(front.app) or is_pos_title(front.title) or guard.is_blocked(front.app, front.title):
            raise DesktopError("Numbers don't work in that window.")
        self._refuse(front, front.app)
        (wx, wy), (ox, oy), (w, h) = front.origin if self._kwin is not None else (0, 0), screen.origin, screen.size
        out = []
        for app, name, ref, (x, y, _w, _h) in self.desktop.pressable(front.pid, self._kwin is not None):
            at = round((wx + x - ox) / w * 1000), round((wy + y - oy) / h * 1000)
            if all(0 <= v < 1000 for v in at):
                out.append((app, name, ref, at))
        return out

    # -- doing ------------------------------------------------------------------------

    def quick(self, steps: str, anywhere: bool = False) -> str:
        """A command from pos's own fixed list, in whichever app is in front."""
        screen = self._open()
        if anywhere:  # keys the desktop itself takes, such as the volume: no window gets them
            self.check()
            try:
                for step in parse(steps):
                    for _ in range(step.count):
                        for key in step.keys:
                            self._down(screen, "key", key)
                        self._sleep(KEY_DOWN)
                        self._release(screen)
                        self._sleep(KEY_GAP)
            finally:
                self._release(screen)
            return "Done."
        self._sleep(0.15)  # the bubble is just giving the keyboard back
        front, _ = self._windows()
        if front is None:
            raise DesktopError("No window is in front. Click the app first.")
        if guard.is_terminal(front.app):
            raise DesktopError("Quick commands don't work in a terminal.")
        self._cursor = None
        try:
            for step in parse(steps):
                self._one(screen, front.app, step)
        finally:
            self._release(screen)
        return "Done."

    def type_into(self, app: App, title: str, focused: Callable[[], bool], steps: list[tuple[str, str]]) -> None:
        """Types into a control of `app` that takes text only from the keyboard, once it has it."""
        screen = self._open()
        self.check()
        front, _ = self._windows()
        if front is None or front.pid != app.pid or front.title != title:
            front, _ = self._windows(activate=title)
            self._sleep(0.2)
            front, _ = self._windows()
        if front is None or front.pid != app.pid:
            raise DesktopError(f"{app.name or app.process} isn't in front. Ask the user to click it, then try again.")
        if guard.is_terminal(front.app):
            raise DesktopError("That is a terminal, which pos doesn't type into by name.")
        if not focused():
            raise DesktopError("The app didn't give that field the keyboard. Try another way.")
        self._cursor = None
        try:
            for verb, what in steps:
                self._one(screen, front.app, Step("type", text=what) if verb == "type" else Step("press", keys=_keys(what)))
        finally:
            self._release(screen)

    def do(self, app: str, steps: str) -> tuple[bytes | None, str]:
        todo = parse(steps)
        screen = self._open()
        self.check()
        front, _ = self._windows()
        if not self._belongs(front, app):
            front, _ = self._windows(activate=app)
            self._sleep(0.2)
            if self._kwin is None and not self._belongs(front, app):
                raise DesktopError(f"{app} isn't in front. Ask the user to click it, then try again.")
        if any(s.saved and not s.rules and s.reflex is None for s in todo):
            best = self.games.best(front.app, front.title) if front else None
            if best is None:
                raise DesktopError('No rules are saved for this game. Write them after the watch: steps "help" shows how. Nothing was done.')
            def _restore(s: Step) -> Step:
                if not (s.saved and not s.rules and s.reflex is None):
                    return s
                header = f"watch {s.numbers[0]} rest {round(s.rest * 1000)}"
                if best[0].lstrip().startswith("def "):
                    return parse(f"{header} reflex\n{best[0]}")[0]
                return parse(f"{header}\n{best[0]}")[0]
            todo = [_restore(s) for s in todo]
        # From here on, a mouse that moves without pos is the user's, also in a game played with keys.
        self._cursor, self._fired, self.film = getattr(self._kwin, "cursor", None), [], None
        self._hand_off = time.monotonic() + HAND_OFF
        before, sent, recent = screen.screen.latest(), self._sent, time.monotonic() - self._sent_at < RECENT
        last = todo[-1]
        # Something may load after these. Not in a game or a video, which never stand still.
        patient = last.verb in ("click", "double", "aim") or last.verb == "press" and KEYS["enter"] in last.keys
        if patient and screen.screen.wait_news(screen.screen.count, STILL):
            patient = not _differs(before, screen.screen.latest())
        done, problem, end, aim_notes = 0, "", time.monotonic() + MAX_SECONDS, []
        try:
            for step in todo:
                if time.monotonic() > end:
                    problem = "Out of time for one call."
                    break
                if step.verb == "watch":
                    end += self._watch(screen, app, step)
                elif step.verb == "aim":
                    started_aim = time.monotonic()
                    aim_notes.append(self._aim(screen, app, step.text))
                    end += time.monotonic() - started_aim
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
        self._settle(screen, before, patient)
        # A model that starts with a click hasn't seen them; one that watches has its own.
        recall = not any(s.verb == "watch" for s in todo) and time.monotonic() - self._told_at > TOLD
        picture, where = self.look(recall=recall)
        self._hide(before, getattr(self._kwin, "stack", []))  # as in the picture it is compared with
        said = f"Did {done} of {len(todo)} steps." if problem else f"Did {done} step{'s' * (done != 1)}."
        if aim_notes:
            said += " " + " ".join(aim_notes)
        if self._fired:
            said += " Rules used: " + ", ".join(f"{i + 1}. {n} times" for i, n in enumerate(self._fired)) + "."
        if not self._fired and not _differs(before, self._sent):
            said += " Nothing on the screen changed."
            if self._idle == (app, steps):
                said += " The same steps did nothing twice: do something else."
            self._idle = (app, steps)
            if recent and sent is not None and not _differs(sent, self._sent):
                # The model has this very picture; another would be a thousand tokens for nothing.
                picture = None
                said += " The last picture still holds (desktop_screen shows it again)."
        else:
            self._idle = None
        return picture, f"{'Error: ' + problem + ' ' if problem else ''}{said} {where}"

    def _one(self, screen: Any, app: str, step: Step, fast: bool = False, window: Window | None = None) -> None:
        self.check()
        if step.verb == "wait":
            self._pause(step.numbers[0] / 1000)
            return
        place = step.place if step.verb == "scroll" else step.numbers if len(step.numbers) in (2, 4) else None
        at = (place[0] / 1000, place[1] / 1000) if place else None
        if not fast:
            window = self._receiver(app, at)
        elif at:
            x1, y1, x2, y2 = AREAS[self.options.area]
            if not (x1 <= at[0] * 1000 <= x2 and y1 <= at[1] * 1000 <= y2):
                raise DesktopError(f"The user shares only the {self.options.area} half of the screen.")
            self._not_the_bubble(at)
        if window is not None and step.verb in ("press", "hold") and KEYS["enter"] in step.keys:
            self._may_send(window, app)
        if window is not None and step.verb == "type" and self.desktop.password_focused(window.pid):
            raise DesktopError("That is a password field, which pos doesn't fill in. Ask the user to type it.")
        if not fast:
            self._users_mouse(app)
        if at:
            if not self._watching and self._marks is not None and step.verb in ("click", "right", "middle", "double", "drag", "swipe"):
                self._marks.pulse(place[0], place[1])
            self._glide(screen, *at)
        if step.verb in ("click", "right", "middle", "double"):
            button = step.verb if step.verb in ("right", "middle") else "left"
            for _ in range(2 if step.verb == "double" else 1):
                self._down(screen, "button", button)
                self._sleep(KEY_DOWN)
                self._release(screen)
                self._sleep(KEY_GAP)
        elif step.verb == "drag":
            x2, y2 = step.numbers[2] / 1000, step.numbers[3] / 1000
            if not fast:
                self._receiver(app, (x2, y2))
            self._down(screen, "button", "left")
            for i in range(1, 9):
                self._move(screen, at[0] + (x2 - at[0]) * i / 8, at[1] + (y2 - at[1]) * i / 8)
                self._sleep(0.015)
            self._release(screen)
        elif step.verb == "swipe":
            x2, y2 = step.numbers[2] / 1000, step.numbers[3] / 1000
            if not fast:
                self._receiver(app, (x2, y2))
            self._down(screen, "button", "left")
            for i in range(1, 5):
                self._move(screen, at[0] + (x2 - at[0]) * i / 4, at[1] + (y2 - at[1]) * i / 4)
                self._sleep(0.006)
            self._release(screen)
        elif step.verb == "scroll":
            for _ in range(step.count):
                self.check()
                screen.scroll(*step.numbers)
                self._sleep(0.01)
        elif step.verb in ("press", "hold"):
            for n in range(step.count):
                if not fast and n and n % 5 == 0:
                    self._receiver(app, None)
                self.check()
                for key in step.keys:
                    self._down(screen, "key", key)
                self._pause(step.numbers[0] / 1000 if step.verb == "hold" else KEY_DOWN)
                self._release(screen)
                self._sleep(KEY_GAP)
        elif step.verb == "type":
            for n, char in enumerate(step.text):
                if not fast and n % 20 == 0:
                    self._receiver(app, None)  # a dialog may have taken the keyboard
                self.check()
                self._down(screen, "key", keysym(char))
                self._release(screen)
                self._sleep(0.004)

    def _aim(self, screen: Any, app: str, instruction: str) -> str:
        """Delegate visual clicking/dragging/scrolling to a local Dexter-1 pointer server."""
        url = self.options.dexter_url
        if not url:
            raise DesktopError("No Dexter pointer server is configured. Set its URL in Settings → Plugins → desktop.")
        self._can_hide()
        from pos.desktop.dexter import DexterClient

        def get_frame() -> tuple[int, Any]:
            if self._kwin is not None:
                self._windows()
            shot = screen.screen.latest().copy()
            self._hide(shot, getattr(self._kwin, "stack", []))
            return screen.screen.count, shot

        def dispatch(step_str: str) -> None:
            for one in parse(step_str):
                self._one(screen, app, one)

        def check() -> None:
            self.check()
            self._users_mouse(app)

        result = DexterClient(url).run(instruction, get_frame, dispatch, check)
        return (
            f"Dexter ({result.status}): {result.steps} action{'s' * (result.steps != 1)} "
            f"({result.presses} press{'es' * (result.presses != 1)}, {result.scrolls} scroll{'s' * (result.scrolls != 1)}) "
            f"in {result.elapsed:.1f}s."
        )

    def _watch(self, screen: Any, app: str, step: Step) -> float:
        """Acts on the rules, reflex, or NitroGen until the time is up; returns how long that took."""
        started = time.monotonic()
        slots = 1 if (step.reflex is not None or step.nitrogen) else len(step.rules)
        self._fired = [0] * slots
        rested = [0.0] * slots
        film: deque[Any] = deque(maxlen=FILM)
        game, self._lasted = self._windows()[0], 0.0
        self._watching = True
        try:
            self._follow(screen, app, step, rested, film)
        finally:  # after a Stop too: those rules were still playing
            self._watching = False
            if film:
                self.film = _strip(list(film))
            if game and any(self._fired) and not step.nitrogen:
                self.games.keep(game.app, game.title, step.text, self._lasted)
        return time.monotonic() - started

    def _follow(self, screen: Any, app: str, step: Step, rested: list[float], film: deque[Any]) -> None:
        started = news = time.monotonic()
        seen, glanced, filmed = -1, 0.0, 0.0
        view = game = None
        reflex_state: dict[str, Any] = {}
        slow_frames = 0
        nitrogen_client = None
        pick_nitrogen_keys = None
        if step.nitrogen:
            if not self.options.nitrogen_url:
                raise DesktopError("No NitroGen game server is configured. Set its URL in Settings → Plugins → desktop.")
            self._can_hide()
            from pos.desktop.nitrogen import NitroGenClient, pick_keys as pick_nitrogen_keys

            nitrogen_client = NitroGenClient(self.options.nitrogen_url)
            nitrogen_client.reset()
        try:
            while (now := time.monotonic()) < started + step.numbers[0]:
                self.check()
                if now - glanced >= GLANCE:
                    game = self._receiver(app, None)  # else it would go on watching whatever came in front
                    self._users_mouse(app)
                    glanced = now
                if not screen.screen.wait_news(seen, 0.1):
                    if now - news > FROZEN:
                        break
                    continue
                seen = screen.screen.count
                picture = screen.screen.latest()
                if now - filmed >= FILM_GAP:
                    # News may be a clock in the panel, or the bubble saying what pos does.
                    old, view = view, self._game_view(picture, game)
                    if old is None or any(abs(a - b) > 8 for a, b in zip(old, view, strict=False)) or len(old) != len(view):
                        news = now
                        self._lasted = now - started
                    elif now - news > FROZEN:
                        break
                    shot = picture.copy()
                    self._hide(shot, getattr(self._kwin, "stack", []))
                    film.append(shot)
                    filmed = now
                if step.nitrogen:
                    assert nitrogen_client is not None and pick_nitrogen_keys is not None
                    if now < rested[0]:
                        continue
                    crop = self._crop_game(picture, game)
                    pred = nitrogen_client.predict(crop)
                    keys = pick_nitrogen_keys(pred)
                    if not keys:
                        continue
                    self._fired[0] += 1
                    rested[0] = now + step.rest
                    for k in keys:
                        self._one(screen, app, Step("press", keys=_keys(k)), fast=True, window=game)
                    continue
                if step.reflex is not None:
                    if now < rested[0]:
                        continue
                    frame = Frame(picture, _COLOUR_LUT)
                    t0 = time.monotonic()
                    try:
                        raw_action = step.reflex(frame, reflex_state)
                    except Exception as e:  # noqa: BLE001
                        raise DesktopError(f"Reflex error ({type(e).__name__}: {e}).") from None
                    if time.monotonic() - t0 > FRAME_BUDGET:
                        slow_frames += 1
                        if slow_frames >= MAX_SLOW_FRAMES:
                            raise DesktopError("Reflex decide() exceeded the 50ms per-frame time budget.")
                    else:
                        slow_frames = 0
                    action = validate_action(raw_action)
                    if action is None:
                        continue
                    self._fired[0] += 1
                    rested[0] = now + step.rest
                    if action == "stop":
                        return
                    for one in parse(action):
                        self._one(screen, app, one, fast=True, window=game)
                    continue
                for i, rule in enumerate(step.rules):
                    if now < rested[i] or not all(_shows(picture, place, name) is wanted for place, name, wanted in rule.conditions):
                        continue
                    self._fired[i] += 1
                    rested[i] = now + step.rest
                    if not rule.steps:
                        return
                    for one in rule.steps:
                        self._one(screen, app, one, fast=True, window=game)
                    break  # the picture is old now
        finally:
            if nitrogen_client is not None:
                nitrogen_client.close()

    def _crop_game(self, picture: Any, game: Window | None) -> Any:
        """Masks private windows and crops to the active game window if KWin knows its rect."""
        shot = picture.copy()
        self._hide(shot, getattr(self._kwin, "stack", []))
        front = next(
            (rect for title, app, rect, _solid in reversed(getattr(self._kwin, "stack", []))
             if game and (title, app) == (game.title, game.app)),
            None,
        )
        if front:
            (ox, oy), (sw, sh), (w, h) = self._screen.origin, self._screen.size, shot.size
            x, y, wide, high = front
            at = ((x - ox) * w / sw, (y - oy) * h / sh, (x + wide - ox) * w / sw, (y + high - oy) * h / sh)
            area = tuple(min(max(0, round(v)), m) for v, m in zip(at, (w, h, w, h), strict=True))
            if area[2] > area[0] and area[3] > area[1]:
                shot = shot.crop(area)
        return shot

    def _game_view(self, picture: Any, game: Window | None) -> bytes:
        """The game's window, small and grey, without pos's bubble: what tells whether a game still moves."""
        (ox, oy), (sw, sh), (w, h) = self._screen.origin, self._screen.size, picture.size

        def box(x: float, y: float, wide: float, high: float) -> tuple[int, int, int, int]:
            at = ((x - ox) * w / sw, (y - oy) * h / sh, (x + wide - ox) * w / sw, (y + high - oy) * h / sh)
            return tuple(min(max(0, round(v)), m) for v, m in zip(at, (w, h, w, h), strict=True))

        picture = picture.copy()
        if place := self._bubble():
            picture.paste((0, 0, 0), box(place["x"], place["y"], place["width"], place["height"]))
        front = next((rect for title, app, rect, _solid in reversed(getattr(self._kwin, "stack", []))
                      if game and (title, app) == (game.title, game.app)), None)
        area = box(*front) if front else (0, 0, w, h)
        if area[2] > area[0] and area[3] > area[1]:
            picture = picture.crop(area)
        return picture.convert("L").resize((160, 90), 4).tobytes()

    def _pause(self, seconds: float) -> None:
        while seconds > 0:
            self.check()
            self._sleep(min(seconds, 0.05))
            seconds -= 0.05

    def _glide(self, screen: Any, x: float, y: float) -> None:
        """Moves the mouse there, at the speed the user chose. A watched game can't wait for that."""
        seconds = 0.0 if self._watching else MOUSE[self.options.mouse]
        start = self._cursor or getattr(self._kwin, "cursor", None)
        if seconds and start:
            sx, sy = ((s - o) / max(1, n - 1) for s, o, n in zip(start, screen.origin, screen.size, strict=True))
            for i in range(1, count := round(seconds / 0.015)):
                self.check()
                share = i / count
                share *= share * (3 - 2 * share)  # sets off and arrives gently
                self._move(screen, min(1, max(0, sx + (x - sx) * share)), min(1, max(0, sy + (y - sy) * share)))
                self._sleep(0.015)
        self._move(screen, x, y)

    def _move(self, screen: Any, x: float, y: float) -> None:
        self._hand_off = 0.0  # from now on pos knows where it put the mouse
        screen.move(x, y)
        self._cursor = (screen.origin[0] + x * (screen.size[0] - 1), screen.origin[1] + y * (screen.size[1] - 1))

    def _down(self, screen: Any, kind: str, what: Any) -> None:
        self._pressed.append((kind, what))  # first, so a failure in between still lets go
        getattr(screen, kind)(what, True)

    def _release(self, screen: Any) -> None:
        while self._pressed:
            kind, what = self._pressed.pop()
            getattr(screen, kind)(what, False)


def _differs(a: Any, b: Any) -> bool:
    """Whether two pictures show more than a caret's or a clock's difference."""
    from PIL import ImageChops

    if a.size != b.size:
        return True
    changed = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 20 else 0)
    return changed.histogram()[255] > SPECKS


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


def _shows(picture: Any, place: tuple[int, ...], name: str) -> bool:
    if len(place) == 2:
        return _patch(picture, *place) == name
    w, h = picture.size
    left, top, right, bottom = place[0] * w // 1000, place[1] * h // 1000, place[2] * w // 1000, place[3] * h // 1000
    area = picture.crop((left, top, max(left + 1, right), max(top + 1, bottom)))
    # Every few pixels is enough, and keeps this well under a frame's time.
    small = area.resize((min(area.width, SAMPLES), min(area.height, SAMPLES)), 0)
    raw = small.tobytes()
    lut = _COLOUR_LUT
    count = sum(lut[((raw[i] >> 4) << 8) | ((raw[i + 1] >> 4) << 4) | (raw[i + 2] >> 4)] == name for i in range(0, len(raw), 3))
    return count >= max(1, SHARE * small.width * small.height)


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
