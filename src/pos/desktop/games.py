"""The rules that did best in each game, kept for the next chat.

Working out watch rules takes a model several lost games. The ones that
lasted longest are written down on this computer and shown when the same
window is looked at again. They are only a suggestion: to use them the model
has to ask for them ("watch 60 saved"), through the same approvals as any
other steps.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

MAX_GAMES = 50
MAX_RULES = 4000  # characters
WORTH_KEEPING = 5.0  # seconds a run must last


def _key(app: str, title: str) -> str:
    """One name for a game: its title often shows the score."""
    return " ".join(re.sub(r"\d+", "", f"{app} | {title}").split()).lower()[:200]


class Games:
    def __init__(self, file: Path | None) -> None:
        self._file = file

    def _load(self) -> dict[str, Any]:
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8")) if self._file else {}
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in saved.items() if isinstance(v, dict) and isinstance(v.get("rules"), str)
                and isinstance(v.get("seconds"), int | float)} if isinstance(saved, dict) else {}

    def best(self, app: str, title: str) -> tuple[str, float] | None:
        """The rules that lasted longest here, and for how many seconds."""
        saved = self._load().get(_key(app, title))
        return (saved["rules"], saved["seconds"]) if saved else None

    def keep(self, app: str, title: str, rules: str, seconds: float) -> None:
        """Writes the rules down if they did better than those before."""
        # Typed text may be private, and no game's rules need it.
        if self._file is None or seconds < WORTH_KEEPING or len(rules) > MAX_RULES or re.search(r"[:;]\s*type\b", rules, re.I):
            return
        games, key = self._load(), _key(app, title)
        if key in games and games[key]["seconds"] >= seconds:
            return
        games[key] = {"rules": rules, "seconds": round(seconds, 1), "at": int(time.time())}
        newest = sorted(games.items(), key=lambda g: g[1].get("at") or 0, reverse=True)[:MAX_GAMES]
        new = self._file.with_suffix(".tmp")
        try:
            with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(dict(newest), f, ensure_ascii=False)
            new.replace(self._file)
        except OSError:
            pass  # only a help for next time
