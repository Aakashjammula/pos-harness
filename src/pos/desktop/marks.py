"""Showing the user where: circles, boxes, arrows and notes drawn over the screen.

For "where do I click?": pos points and the user does it. The drawing is a
window of its own that lets every click through and goes away by itself.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pos.desktop.atspi import DesktopError
from pos.desktop.bubble import views

HERE = Path(__file__).resolve().parent
MAX_MARKS = 12
MAX_NOTE = 160
SECONDS = (1, 60)
# How many places each mark needs.
_KINDS = {"circle": 1, "arrow": 1, "note": 1, "box": 2}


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


class Marks:
    """What is drawn now. New marks replace the old ones."""

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._file: Path | None = None

    def show(self, marks: str, seconds: int) -> str:
        return self.draw(parse(marks), seconds)

    def draw(self, found: list[dict[str, Any]], seconds: int) -> str:
        seconds = min(SECONDS[1], max(SECONDS[0], seconds))
        self.clear()
        command, env = _drawer(os.environ)
        fd, name = tempfile.mkstemp(prefix="pos-marks-", suffix=".json", dir=os.environ.get("XDG_RUNTIME_DIR") or None)
        self._file = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"marks": found, "seconds": seconds}, f)
        try:
            self._process = subprocess.Popen(
                [*command, "--", name], env={**views.window_env(os.environ), **env, "QML_XHR_ALLOW_FILE_READ": "1"},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.clear()
            raise DesktopError(f"Can't draw on the screen ({type(e).__name__}).") from None
        try:
            self._process.wait(0.5)
        except subprocess.TimeoutExpired:
            return f"Showing {len(found)} mark{'s' * (len(found) != 1)} for {seconds} seconds. The user can click through them."
        self.clear()
        raise DesktopError("The drawing couldn't be shown on this desktop. Describe the place in words instead.")

    def clear(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
        if self._file is not None:
            self._file.unlink(missing_ok=True)
            self._file = None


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
