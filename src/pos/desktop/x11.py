"""Seeing the screen and using the mouse and keyboard on X11, through XTEST.

X11 asks nobody: any program may do this. pos's own switch and approvals
are the only gate here.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import time
from collections.abc import Callable
from typing import Any

from pos.desktop.atspi import DesktopError

MAX_EDGE = 1280
_BUTTONS = {"left": 1, "middle": 2, "right": 3}


class X11:
    def __init__(self, check: Callable[[], None]) -> None:
        self.check = check
        x, t = (ctypes.util.find_library(n) for n in ("X11", "Xtst"))
        if not x or not t:
            raise DesktopError("Using the mouse and keyboard on X11 needs the libXtst library.")
        self._x, self._t = ctypes.CDLL(x), ctypes.CDLL(t)
        self._x.XOpenDisplay.restype = ctypes.c_void_p
        for name in ("XDefaultScreen", "XFlush", "XSync", "XCloseDisplay"):
            getattr(self._x, name).argtypes = [ctypes.c_void_p] + ([ctypes.c_int] if name == "XSync" else [])
        for name in ("XDisplayWidth", "XDisplayHeight"):
            getattr(self._x, name).argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._x.XkbKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int]
        self._x.XkbKeycodeToKeysym.restype = ctypes.c_ulong
        self._x.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        self._x.XChangeKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                                   ctypes.POINTER(ctypes.c_ulong), ctypes.c_int]
        self._t.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        for name in ("XTestFakeButtonEvent", "XTestFakeKeyEvent"):
            getattr(self._t, name).argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self._d = self._x.XOpenDisplay(None)
        if not self._d:
            raise DesktopError("No X11 display to connect to.")
        screen = self._x.XDefaultScreen(self._d)
        self.size = (self._x.XDisplayWidth(self._d, screen), self._x.XDisplayHeight(self._d, screen))
        self.origin = (0, 0)
        self.screen = self
        self._spare: int | None = None

    # -- the picture ---------------------------------------------------------------

    count = 0

    def latest(self, timeout: float = 5.0) -> Any:
        from PIL import ImageGrab

        picture = ImageGrab.grab(xdisplay="")
        self.count += 1
        picture.thumbnail((MAX_EDGE, MAX_EDGE))
        return picture.convert("RGB")

    def sharp(self) -> Any:
        """One picture at the screen's full size."""
        from PIL import ImageGrab

        return ImageGrab.grab(xdisplay="").convert("RGB")

    def wait_news(self, seen: int, timeout: float) -> bool:
        time.sleep(min(timeout, 0.025))  # X11 is asked for pictures; nothing announces them
        return True

    alive = True

    # -- input ----------------------------------------------------------------------

    def move(self, x: float, y: float) -> None:
        self._t.XTestFakeMotionEvent(self._d, -1, round(x * (self.size[0] - 1)), round(y * (self.size[1] - 1)), 0)
        self._x.XFlush(self._d)

    def button(self, name: str, down: bool) -> None:
        self._t.XTestFakeButtonEvent(self._d, _BUTTONS[name], int(down), 0)
        self._x.XFlush(self._d)

    def scroll(self, right: int, down: int) -> None:
        for count, wheel in ((down, 5), (-down, 4), (right, 7), (-right, 6)):
            for _ in range(max(0, count)):
                for pressed in (1, 0):
                    self._t.XTestFakeButtonEvent(self._d, wheel, pressed, 0)
        self._x.XFlush(self._d)

    def key(self, keysym: int, down: bool) -> None:
        code = self._x.XKeysymToKeycode(self._d, keysym)
        shifted = bool(code) and self._x.XkbKeycodeToKeysym(self._d, code, 0, 0) != keysym \
            and self._x.XkbKeycodeToKeysym(self._d, code, 0, 1) == keysym
        if not code:
            code = self._lend(keysym)
        shift = self._x.XKeysymToKeycode(self._d, 0xFFE1)
        if shifted and down:
            self._t.XTestFakeKeyEvent(self._d, shift, 1, 0)
        self._t.XTestFakeKeyEvent(self._d, code, int(down), 0)
        if shifted and not down:
            self._t.XTestFakeKeyEvent(self._d, shift, 0, 0)
        self._x.XFlush(self._d)

    def _lend(self, keysym: int) -> int:
        """Puts a character the layout lacks on a key nobody uses."""
        if self._spare is None:
            low, high = ctypes.c_int(), ctypes.c_int()
            self._x.XDisplayKeycodes(self._d, ctypes.byref(low), ctypes.byref(high))
            self._spare = next((c for c in range(high.value, low.value, -1)
                                if not self._x.XkbKeycodeToKeysym(self._d, c, 0, 0)), high.value)
        self._x.XChangeKeyboardMapping(self._d, self._spare, 2, (ctypes.c_ulong * 2)(keysym, keysym), 1)
        self._x.XSync(self._d, 0)
        time.sleep(0.02)  # the app must read the new layout first
        return self._spare

    def close(self) -> None:
        if self._d:
            if self._spare is not None:
                self._x.XChangeKeyboardMapping(self._d, self._spare, 2, (ctypes.c_ulong * 2)(0, 0), 1)
            self._x.XCloseDisplay(self._d)
            self._d = None
