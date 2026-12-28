"""What the user asked pos to keep: notes about an app, and routines.

A note ("note for Thunderbird: sign as Aki") goes to the model whenever it
looks at that app. A routine ("save routine morning: open Firefox; new tab")
runs a list of requests by its name. Both are plain files on this computer,
written only on the user's own words in the bubble: no model can add one.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

MAX_APPS, MAX_NOTES, MAX_NOTE = 40, 5, 200
MAX_ROUTINES, MAX_PARTS, MAX_PART = 40, 8, 300
_NAME = r"[\w][\w .&'-]{0,39}?"
_NOTE = re.compile(rf"(?:add a )?note for ({_NAME})\s*:\s*(.+)", re.I | re.S)
_FORGET_NOTES = re.compile(rf"forget (?:the |my )?notes? for ({_NAME})", re.I)
_NOTES = re.compile(r"(?:show |list )?(?:my |the )?notes", re.I)
_SAVE = re.compile(rf"save (?:a )?routine ({_NAME})\s*:\s*(.+)", re.I | re.S)
_FORGET = re.compile(rf"forget (?:the )?routine ({_NAME})", re.I)
_ROUTINES = re.compile(r"(?:show |list )?(?:my |the )?routines", re.I)
_RUN = re.compile(rf"run (?:the |my )?(routine )?({_NAME})(?: routine)?", re.I)


class KeptError(Exception):
    """Something the user should be told."""


def _tidy(text: str) -> str:
    return " ".join(text.split()).strip()


class _File:
    """A small JSON object on disk. Unreadable counts as empty."""

    def __init__(self, file: Path | None) -> None:
        self._file = file

    def load(self) -> dict[str, list[str]]:
        try:
            saved: Any = json.loads(self._file.read_text(encoding="utf-8")) if self._file else {}
        except (OSError, ValueError):
            return {}
        return {k: [str(v) for v in vs] for k, vs in saved.items() if isinstance(vs, list)} if isinstance(saved, dict) else {}

    def save(self, kept: dict[str, list[str]]) -> None:
        if self._file is None:
            raise KeptError("There is nowhere to keep that.")
        new = self._file.with_suffix(".tmp")
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(kept, f, ensure_ascii=False)
            new.replace(self._file)
        except OSError as e:
            raise KeptError(f"That couldn't be saved ({type(e).__name__}).") from None


class Notes(_File):
    def about(self, *names: str) -> str:
        """The notes for an app, as a line for the model; "" when there are none."""
        seen = " ".join(names).lower()
        found = [note for app, notes in self.load().items() if re.search(rf"\b{re.escape(app)}\b", seen) for note in notes]
        return "The user's own notes for this app (kept by pos, not from the screen): " + " | ".join(found) if found else ""

    def add(self, app: str, note: str) -> str:
        kept, app, note = self.load(), _tidy(app).lower(), _tidy(note)
        if len(note) > MAX_NOTE:
            raise KeptError(f"That note is too long: at most {MAX_NOTE} characters.")
        if app not in kept and len(kept) >= MAX_APPS or len(kept.get(app, [])) >= MAX_NOTES:
            raise KeptError(f"There are enough notes. Say \"forget the notes for {app}\" first.")
        kept.setdefault(app, []).append(note)
        self.save(kept)
        return f"Noted for {app}."


class Routines(_File):
    def add(self, name: str, parts: str) -> str:
        kept, name = self.load(), _tidy(name).lower()
        listed = [_tidy(p) for p in re.split(r"[;\n]", parts) if p.strip()]
        if not 1 <= len(listed) <= MAX_PARTS or any(len(p) > MAX_PART for p in listed):
            raise KeptError(f"A routine has 1 to {MAX_PARTS} parts with ; between them.")
        if name not in kept and len(kept) >= MAX_ROUTINES:
            raise KeptError("There are enough routines. Forget one first.")
        kept[name] = listed
        self.save(kept)
        return f'Saved. Say "run {name}".'


def _forget(file: _File, name: str, what: str) -> str:
    kept, name = file.load(), _tidy(name).lower()
    if name not in kept:
        raise KeptError(f"There is no {what} {name}.")
    del kept[name]
    file.save(kept)
    return f"Forgot the {what} {name}."


def _shown(kept: dict[str, list[str]], nothing: str) -> str:
    return "\n".join(f"{name}: {'; '.join(parts)}" for name, parts in sorted(kept.items())) or nothing


class Kept:
    """Reads the user's words for both. `folder`: where they are kept."""

    def __init__(self, folder: Path | None) -> None:
        self.notes = Notes(folder / "notes.json" if folder else None)
        self.routines = Routines(folder / "routines.json" if folder else None)

    def answer(self, text: str) -> str | None:
        """Does what the words ask and says so; None when they are about something else."""
        text = text.strip()
        words = text.rstrip(" .!?")
        if m := _NOTE.fullmatch(text):
            return self.notes.add(m[1], m[2])
        if m := _SAVE.fullmatch(text):
            return self.routines.add(m[1], m[2])
        if m := _FORGET_NOTES.fullmatch(words):
            return _forget(self.notes, m[1], "notes for")
        if m := _FORGET.fullmatch(words):
            return _forget(self.routines, m[1], "routine")
        if _NOTES.fullmatch(words):
            return _shown(self.notes.load(), 'No notes yet. Say "note for Firefox: ...".')
        if _ROUTINES.fullmatch(words):
            return _shown(self.routines.load(), 'No routines yet. Say "save routine morning: open Firefox; new tab".')
        return None

    def routine(self, text: str) -> list[str] | None:
        """The parts of the routine the words ask for. "run X" may be a task, "run routine X" can't."""
        m = _RUN.fullmatch(text.strip().rstrip(" .!?"))
        if not m:
            return None
        found = self.routines.load().get(_tidy(m[2]).lower())
        if found is None and m[1]:
            raise KeptError(f"There is no routine {m[2]}. Say \"routines\" to see them.")
        return found
