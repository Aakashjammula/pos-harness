"""Whether a folder the browser names is one the agent may work in.

One decision, used by both the chat route and the file panel's routes: the
folder must be an absolute path to a directory that exists right now. There
is no fallback. The agent can write, delete and run commands, so running it
anywhere but the folder the user chose -- the home folder, the server's
working directory -- is never the right answer to a folder that went away.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

FolderErrorCode = Literal["no_folder", "folder_missing", "not_opened"]


class FolderError(Exception):
    """The request names no usable folder.

    Attributes:
        code: "no_folder" when none was given, "folder_missing" when the one
            given is not an existing absolute directory (deleted, renamed,
            replaced by a file, or relative).
        message: What to show the user.
    """

    def __init__(self, code: FolderErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: FolderErrorCode = code
        self.message = message


def folder_exists(folder: str | None) -> bool:
    """True only for an absolute path to a directory that exists now."""
    if not folder:
        return False
    path = Path(folder)
    return path.is_absolute() and path.is_dir()


def require_folder(folder: str | None) -> str:
    """Returns `folder` unchanged when the agent may work in it.

    Raises:
        FolderError: when it is missing or unusable.
    """
    if not folder:
        raise FolderError("no_folder", "Open a folder to start chatting.")
    if not folder_exists(folder):
        raise FolderError("folder_missing", f"This chat's folder no longer exists: {folder}")
    return folder


def _real(folder: str) -> str:
    try:
        return str(Path(folder).resolve())
    except (OSError, RuntimeError):
        return folder


def remember(folder: str) -> None:
    """Records a folder the user opened (the folder picker), across restarts."""
    from pos import db

    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO opened_folders (folder) VALUES (?)", (_real(folder),))


def is_opened(folder: str) -> bool:
    """Whether the user opened `folder`: picked it, has a chat in it, or
    started pos with it as POS_ROOT_DIR.

    The file panel's routes answer only for these. Without this, anything
    able to call the API could read `/etc/passwd` or `~/.ssh` by naming `/`
    as the folder.
    """
    import os

    from pos import db

    real = _real(folder)
    configured = os.environ.get("POS_ROOT_DIR")
    if configured and _real(configured) == real:
        return True
    with db.connect() as conn:
        picked = conn.execute("SELECT 1 FROM opened_folders WHERE folder = ?", (real,)).fetchone()
        if picked:
            return True
        rows = conn.execute("SELECT DISTINCT folder FROM sessions WHERE folder IS NOT NULL").fetchall()
    return any(_real(r[0]) == real for r in rows)


def require_opened(folder: str | None) -> str:
    """require_folder, and also one the user opened (see is_opened).

    Raises:
        FolderError: as require_folder, or "not_opened".
    """
    require_folder(folder)
    assert folder is not None
    if not is_opened(folder):
        raise FolderError("not_opened", "That folder hasn't been opened in pos.")
    return folder
