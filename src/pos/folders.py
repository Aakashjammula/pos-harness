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

FolderErrorCode = Literal["no_folder", "folder_missing"]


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
