"""What the user chose for desktop control: Settings → Plugins → desktop.

pos keeps it in its settings.json. The connector reads it before every call,
so a change counts at once, and holds to it itself: no model can go around it.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

# Seconds the mouse takes to get where it is going.
MOUSE = {"instant": 0.0, "visible": 0.3, "slow": 0.8}
# Part of the screen that is shared, 0 to 1000 both ways.
AREAS = {"all": (0, 0, 1000, 1000), "left": (0, 0, 500, 1000), "right": (500, 0, 1000, 1000),
         "top": (0, 0, 1000, 500), "bottom": (0, 500, 1000, 1000)}
MAX_PRIVATE, MAX_NAME, MAX_URL = 30, 60, 200


@dataclass(frozen=True)
class Options:
    guide_only: bool = False  # shows where things are, never uses them
    private_apps: tuple[str, ...] = ()  # words in an app's name or window title: never read, used or seen
    only_app: str = ""  # the one app pos may see and use; "" for all
    area: str = "all"
    mouse: str = "instant"
    speak: bool = False  # the bubble reads replies out loud
    dexter_url: str = ""  # optional local Dexter-1 WebSocket URL (ws://.../ws)
    nitrogen_url: str = ""  # optional local NVIDIA NitroGen HTTP bridge URL (http://...)

    def public(self) -> dict[str, Any]:
        return {**asdict(self), "private_apps": list(self.private_apps)}


def _dexter_url(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or len(text) > MAX_URL:
        return ""
    from pos.desktop.dexter import DexterError, check_url

    try:
        return check_url(text)
    except DexterError:
        return ""


def _nitrogen_url(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or len(text) > MAX_URL:
        return ""
    from pos.desktop.nitrogen import NitroGenError, check_url

    try:
        return check_url(text)
    except NitroGenError:
        return ""


def tidy(raw: Any) -> Options:
    """Options from JSON; anything that makes no sense there is the default."""
    raw = raw if isinstance(raw, dict) else {}
    names = raw.get("private_apps")
    private = [" ".join(n.split())[:MAX_NAME] for n in names if isinstance(n, str)] if isinstance(names, list | tuple) else []
    only = raw.get("only_app")
    return Options(
        guide_only=raw.get("guide_only") is True,
        private_apps=tuple(dict.fromkeys(n for n in private if len(n) > 1))[:MAX_PRIVATE],
        only_app=" ".join(only.split())[:MAX_NAME] if isinstance(only, str) else "",
        area=raw["area"] if raw.get("area") in AREAS else "all",
        mouse=raw["mouse"] if raw.get("mouse") in MOUSE else "instant",
        speak=raw.get("speak") is True,
        dexter_url=_dexter_url(raw.get("dexter_url")),
        nitrogen_url=_nitrogen_url(raw.get("nitrogen_url")),
    )


def merge(old: Any, changes: dict[str, Any]) -> dict[str, Any]:
    known = {f.name for f in fields(Options)}
    return tidy({**tidy(old).public(), **{k: v for k, v in changes.items() if k in known}}).public()


class Reader:
    """The options as they are now. A file that can't be read leaves the last ones in force."""

    def __init__(self, file: Path | None) -> None:
        self._file, self._last, self._seen = file, Options(), None

    def __call__(self) -> Options:
        try:
            stat = self._file.stat() if self._file else None
            if stat and (seen := (stat.st_mtime_ns, stat.st_size)) != self._seen:
                self._last = tidy(json.loads(self._file.read_text(encoding="utf-8")).get("desktop"))
                self._seen = seen
        except (OSError, ValueError, AttributeError):
            pass
        return self._last
